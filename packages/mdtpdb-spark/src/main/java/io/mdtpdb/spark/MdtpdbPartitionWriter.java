package io.mdtpdb.spark;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.Iterator;
import org.apache.arrow.memory.RootAllocator;
import org.apache.arrow.vector.VectorSchemaRoot;
import org.apache.spark.TaskContext;
import org.apache.spark.api.java.function.VoidFunction;
import org.apache.spark.sql.Row;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

final class MdtpdbPartitionWriter implements VoidFunction<Iterator<Row>> {
    private static final long serialVersionUID = 1L;
    private static final Logger LOG = LoggerFactory.getLogger(MdtpdbPartitionWriter.class);

    private final MdtpdbSinkOptions options;
    private final MdtpdbSparkSchema schema;
    private final String writeId;
    private final boolean overwrite;

    MdtpdbPartitionWriter(
            MdtpdbSinkOptions options,
            MdtpdbSparkSchema schema,
            String writeId,
            boolean overwrite) {
        this.options = options;
        this.schema = schema;
        this.writeId = writeId;
        this.overwrite = overwrite;
    }

    @Override
    public void call(Iterator<Row> rows) {
        TaskContext taskContext = TaskContext.get();
        int partitionId = taskContext == null ? 0 : taskContext.partitionId();
        long batchIndex = 0;
        boolean sentAny = false;
        MdtpdbFlightClient client = null;
        try (RootAllocator allocator = new RootAllocator(Long.MAX_VALUE)) {
            VectorSchemaRoot root = null;
            int rowsInBatch = 0;
            try {
                while (rows.hasNext()) {
                    Row row = rows.next();
                    if (root == null) {
                        root = newRoot(allocator);
                    }
                    schema.populate(root, row, rowsInBatch);
                    rowsInBatch++;
                    if (rowsInBatch >= options.batchSize) {
                        root.setRowCount(rowsInBatch);
                        if (client == null) {
                            client = new MdtpdbFlightClient(options);
                        }
                        send(client, root, partitionId, batchIndex);
                        LOG.debug(
                                "Wrote Flight batch: table={}, partition={}, batch={}, rows={}",
                                options.table, partitionId, batchIndex, rowsInBatch);
                        sentAny = true;
                        batchIndex++;
                        root.close();
                        root = null;
                        rowsInBatch = 0;
                    }
                }

                if (root != null) {
                    root.setRowCount(rowsInBatch);
                    if (client == null) {
                        client = new MdtpdbFlightClient(options);
                    }
                    send(client, root, partitionId, batchIndex);
                    LOG.debug(
                            "Wrote Flight batch: table={}, partition={}, batch={}, rows={}",
                            options.table, partitionId, batchIndex, rowsInBatch);
                    sentAny = true;
                    root.close();
                    root = null;
                }
            } finally {
                if (root != null) {
                    root.close();
                }
            }

            if (overwrite && !sentAny) {
                VectorSchemaRoot empty = VectorSchemaRoot.create(
                        schema.arrowSchema(), allocator);
                try {
                    empty.allocateNew();
                    empty.setRowCount(0);
                    if (client == null) {
                        client = new MdtpdbFlightClient(options);
                    }
                    send(client, empty, partitionId, 0);
                } finally {
                    empty.close();
                }
            }
        } finally {
            if (client != null) {
                client.close();
            }
        }
    }

    private VectorSchemaRoot newRoot(RootAllocator allocator) {
        VectorSchemaRoot root = VectorSchemaRoot.create(schema.arrowSchema(), allocator);
        root.allocateNew();
        return root;
    }

    private void send(
            MdtpdbFlightClient client,
            VectorSchemaRoot root,
            int partitionId,
            long batchIndex) {
        String mode = overwrite && batchIndex == 0 ? "overwrite" : "append";
        client.put(
                options.table,
                root,
                mode,
                requestId(partitionId, batchIndex));
    }

    private String requestId(int partitionId, long batchIndex) {
        if (!options.idempotent) {
            return null;
        }
        String key = options.requestIdPrefix
                + "|" + options.database
                + "|" + options.schema
                + "|" + options.table
                + "|" + writeId
                + "|" + partitionId
                + "|" + batchIndex;
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(
                    digest.digest(key.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException exc) {
            throw new IllegalStateException("SHA-256 is not available", exc);
        }
    }
}
