package io.mdtpdb.spark;

import java.io.Serializable;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

final class MdtpdbSinkOptions implements Serializable {
    private static final long serialVersionUID = 1L;

    final String host;
    final int port;
    final String database;
    final String schema;
    final String table;
    final String user;
    final String password;
    final boolean tls;
    final String tlsCaPath;
    final boolean idempotent;
    final String requestIdPrefix;
    final int batchSize;

    private MdtpdbSinkOptions(
            String host,
            int port,
            String database,
            String schema,
            String table,
            String user,
            String password,
            boolean tls,
            String tlsCaPath,
            boolean idempotent,
            String requestIdPrefix,
            int batchSize) {
        this.host = host;
        this.port = port;
        this.database = database;
        this.schema = schema;
        this.table = table;
        this.user = user;
        this.password = password;
        this.tls = tls;
        this.tlsCaPath = tlsCaPath;
        this.idempotent = idempotent;
        this.requestIdPrefix = requestIdPrefix;
        this.batchSize = batchSize;
    }

    static MdtpdbSinkOptions from(Map<String, String> raw) {
        Map<String, String> options = new HashMap<>();
        raw.forEach((key, value) -> options.put(key.toLowerCase(Locale.ROOT), value));

        String table = value(options, "mdtpdb.table", null);
        if (table == null || table.isBlank()) {
            table = value(options, "path", null);
        }
        if (table == null || table.isBlank()) {
            throw new IllegalArgumentException(
                    "MDTPDB Spark sink requires option 'mdtpdb.table'");
        }

        int port = parsePositiveInt(value(options, "mdtpdb.port", "8815"), "mdtpdb.port");
        int batchSize = parsePositiveInt(
                value(options, "mdtpdb.batch.size", "100000"), "mdtpdb.batch.size");

        return new MdtpdbSinkOptions(
                value(options, "mdtpdb.host", "127.0.0.1"),
                port,
                value(options, "mdtpdb.database", "main"),
                value(options, "mdtpdb.schema", "public"),
                table,
                value(options, "mdtpdb.user", "admin"),
                value(options, "mdtpdb.password", ""),
                Boolean.parseBoolean(value(options, "mdtpdb.tls", "false")),
                value(options, "mdtpdb.tls.ca.path", ""),
                Boolean.parseBoolean(value(options, "mdtpdb.idempotent", "true")),
                value(options, "mdtpdb.request.id.prefix", "mdtpdb-spark"),
                batchSize);
    }

    private static String value(Map<String, String> options, String key, String fallback) {
        String value = options.get(key);
        return value == null || value.isBlank() ? fallback : value;
    }

    private static int parsePositiveInt(String value, String key) {
        int parsed;
        try {
            parsed = Integer.parseInt(value);
        } catch (NumberFormatException exc) {
            throw new IllegalArgumentException(key + " must be a positive integer", exc);
        }
        if (parsed <= 0) {
            throw new IllegalArgumentException(key + " must be a positive integer");
        }
        return parsed;
    }
}
