package io.mdtpdb.kafka.connect;

import java.util.Map;
import org.apache.kafka.common.config.AbstractConfig;
import org.apache.kafka.common.config.ConfigDef;
import org.apache.kafka.common.config.ConfigDef.Importance;
import org.apache.kafka.common.config.ConfigDef.Type;

public final class MdtpdbSinkConfig extends AbstractConfig {
    public static final String HOST_CONFIG = "mdtpdb.host";
    public static final String PORT_CONFIG = "mdtpdb.port";
    public static final String DATABASE_CONFIG = "mdtpdb.database";
    public static final String SCHEMA_CONFIG = "mdtpdb.schema";
    public static final String USER_CONFIG = "mdtpdb.user";
    public static final String PASSWORD_CONFIG = "mdtpdb.password";
    public static final String TABLE_CONFIG = "mdtpdb.table";
    public static final String TLS_CONFIG = "mdtpdb.tls";
    public static final String TLS_CA_PATH_CONFIG = "mdtpdb.tls.ca.path";
    public static final String IDEMPOTENT_CONFIG = "mdtpdb.idempotent";
    public static final String REQUEST_ID_PREFIX_CONFIG = "mdtpdb.request.id.prefix";

    private static final ConfigDef CONFIG_DEF = new ConfigDef()
            .define(HOST_CONFIG, Type.STRING, "127.0.0.1", Importance.HIGH,
                    "MDTPDB Arrow Flight host.")
            .define(PORT_CONFIG, Type.INT, 8815, Importance.HIGH,
                    "MDTPDB Arrow Flight port.")
            .define(DATABASE_CONFIG, Type.STRING, "main", Importance.HIGH,
                    "Target MDTPDB database.")
            .define(SCHEMA_CONFIG, Type.STRING, "public", Importance.MEDIUM,
                    "Target schema inside the database.")
            .define(USER_CONFIG, Type.STRING, "admin", Importance.MEDIUM,
                    "MDTPDB user.")
            .define(PASSWORD_CONFIG, Type.PASSWORD, "", Importance.HIGH,
                    "MDTPDB password.")
            .define(TABLE_CONFIG, Type.STRING, "", Importance.MEDIUM,
                    "Optional target table. Empty means the Kafka topic name; ${topic} is supported.")
            .define(TLS_CONFIG, Type.BOOLEAN, false, Importance.MEDIUM,
                    "Use TLS for the Flight connection.")
            .define(TLS_CA_PATH_CONFIG, Type.STRING, "", Importance.MEDIUM,
                    "Optional PEM CA bundle path for TLS.")
            .define(IDEMPOTENT_CONFIG, Type.BOOLEAN, true, Importance.MEDIUM,
                    "Derive a stable MDTPDB request_id for Flight ingestion retries.")
            .define(REQUEST_ID_PREFIX_CONFIG, Type.STRING, "mdtpdb-connect", Importance.LOW,
                    "Prefix used when deriving an idempotent request_id.");

    public MdtpdbSinkConfig(Map<String, String> props) {
        super(CONFIG_DEF, props, false);
    }

    public static ConfigDef configDef() {
        return CONFIG_DEF;
    }

    public String host() {
        return getString(HOST_CONFIG);
    }

    public int port() {
        return getInt(PORT_CONFIG);
    }

    public String database() {
        return getString(DATABASE_CONFIG);
    }

    public String schema() {
        return getString(SCHEMA_CONFIG);
    }

    public String user() {
        return getString(USER_CONFIG);
    }

    public String password() {
        return getPassword(PASSWORD_CONFIG).value();
    }

    public String table() {
        return getString(TABLE_CONFIG);
    }

    public boolean tls() {
        return getBoolean(TLS_CONFIG);
    }

    public String tlsCaPath() {
        return getString(TLS_CA_PATH_CONFIG);
    }

    public boolean idempotent() {
        return getBoolean(IDEMPOTENT_CONFIG);
    }

    public String requestIdPrefix() {
        return getString(REQUEST_ID_PREFIX_CONFIG);
    }
}
