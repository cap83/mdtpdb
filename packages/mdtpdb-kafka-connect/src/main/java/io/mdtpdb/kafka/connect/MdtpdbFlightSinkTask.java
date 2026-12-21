package io.mdtpdb.kafka.connect;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.apache.arrow.memory.RootAllocator;
import org.apache.arrow.vector.VectorSchemaRoot;
import org.apache.kafka.clients.consumer.OffsetAndMetadata;
import org.apache.kafka.common.TopicPartition;
import org.apache.kafka.connect.errors.ConnectException;
import org.apache.kafka.connect.sink.SinkRecord;
import org.apache.kafka.connect.sink.SinkTask;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

public final class MdtpdbFlightSinkTask extends SinkTask {
    private static final Logger LOG = LoggerFactory.getLogger(MdtpdbFlightSinkTask.class);

    private MdtpdbSinkConfig config;
    private MdtpdbFlightClient client;
    private RootAllocator allocator;

    @Override
    public void start(Map<String, String> props) {
        config = new MdtpdbSinkConfig(props);
        client = new MdtpdbFlightClient(config);
        allocator = new RootAllocator(Long.MAX_VALUE);
    }

    @Override
    public void put(Collection<SinkRecord> records) {
        if (records == null || records.isEmpty()) {
            return;
        }

        Map<String, List<SinkRecord>> groups = new LinkedHashMap<>();
        for (SinkRecord record : records) {
            if (record.value() == null) {
                LOG.debug("Skipping tombstone on {}-{}@{}",
                        record.topic(), record.kafkaPartition(), record.kafkaOffset());
                continue;
            }
            if (record.valueSchema() == null) {
                throw new ConnectException(
                        "MDTPDB sink requires a value schema; configure JsonConverter with "
                                + "schemas.enable=true or use Avro/Protobuf.");
            }
            if (record.valueSchema().type()
                    != org.apache.kafka.connect.data.Schema.Type.STRUCT) {
                throw new ConnectException(
                        "MDTPDB sink requires a top-level Struct value, got "
                                + record.valueSchema().type());
            }
            String table = targetTable(record.topic());
            groups.computeIfAbsent(table, key -> new ArrayList<>()).add(record);
        }

        for (Map.Entry<String, List<SinkRecord>> entry : groups.entrySet()) {
            putGroup(entry.getKey(), entry.getValue());
        }
    }

    private void putGroup(String table, List<SinkRecord> records) {
        org.apache.kafka.connect.data.Schema schema = records.get(0).valueSchema();
        for (SinkRecord record : records) {
            if (!schema.equals(record.valueSchema())) {
                throw new ConnectException(
                        "MDTPDB sink requires one value schema per target table; "
                                + "different schemas were observed for table " + table);
            }
        }

        VectorSchemaRoot root = VectorSchemaRoot.create(
                ConnectArrowConverter.toArrowSchema(schema), allocator);
        try {
            root.allocateNew();
            ConnectArrowConverter.populate(root, schema, records);
            LOG.debug("Prepared Flight batch for {}: records={}, arrowRows={}, fields={}",
                    table, records.size(), root.getRowCount(), schema.fields().size());
            String requestId = requestId(table, records);
            Map<String, Object> result = client.put(
                    table, root, config.database(), config.schema(), requestId);
            LOG.info("Loaded {} rows into {}.{}.{} via Arrow Flight (request_id={})",
                    result.getOrDefault("rows", records.size()),
                    config.database(), config.schema(), table, requestId);
        } finally {
            root.close();
        }
    }

    private String targetTable(String topic) {
        String configured = config.table();
        if (configured == null || configured.isBlank()) {
            return topic;
        }
        return configured.replace("${topic}", topic);
    }

    private String requestId(String table, List<SinkRecord> records) {
        if (!config.idempotent()) {
            return null;
        }
        List<String> positions = new ArrayList<>();
        for (SinkRecord record : records) {
            positions.add(record.topic() + ":" + record.kafkaPartition() + ":"
                    + record.kafkaOffset());
        }
        Collections.sort(positions);
        String key = config.requestIdPrefix()
                + "|" + config.database()
                + "|" + config.schema()
                + "|" + table
                + "|" + String.join(",", positions);
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(digest.digest(key.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException exc) {
            throw new ConnectException("SHA-256 is not available", exc);
        }
    }

    @Override
    public void flush(Map<TopicPartition, OffsetAndMetadata> currentOffsets) {
        // put() sends each batch to Flight and waits for its acknowledgement.
    }

    @Override
    public void stop() {
        if (client != null) {
            client.close();
            client = null;
        }
        if (allocator != null) {
            allocator.close();
            allocator = null;
        }
    }

    @Override
    public String version() {
        return "0.1.0";
    }
}
