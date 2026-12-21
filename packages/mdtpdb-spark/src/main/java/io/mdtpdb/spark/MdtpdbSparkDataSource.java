package io.mdtpdb.spark;

import java.util.Collections;
import java.util.HashMap;
import java.util.Map;
import java.util.UUID;
import org.apache.spark.api.java.JavaRDD;
import org.apache.spark.sql.Dataset;
import org.apache.spark.sql.Row;
import org.apache.spark.sql.SQLContext;
import org.apache.spark.sql.SaveMode;
import org.apache.spark.sql.sources.BaseRelation;
import org.apache.spark.sql.sources.CreatableRelationProvider;
import org.apache.spark.sql.sources.DataSourceRegister;
import scala.collection.JavaConverters;

public final class MdtpdbSparkDataSource
        implements CreatableRelationProvider, DataSourceRegister {
    @Override
    public String shortName() {
        return "mdtpdb";
    }

    @Override
    public BaseRelation createRelation(
            SQLContext sqlContext,
            SaveMode mode,
            scala.collection.immutable.Map<String, String> parameters,
            Dataset<Row> data) {
        Map<String, String> optionMap = new HashMap<>(
                JavaConverters.mapAsJavaMap(parameters));
        MdtpdbSinkOptions options = MdtpdbSinkOptions.from(optionMap);
        MdtpdbSparkSchema schema = MdtpdbSparkSchema.from(data.schema());

        boolean overwrite = mode == SaveMode.Overwrite;
        if (mode == SaveMode.ErrorIfExists && tableExists(options)) {
            throw new IllegalStateException(
                    "MDTPDB table already exists: "
                            + options.database + "." + options.schema + "." + options.table);
        }
        if (mode == SaveMode.Ignore && tableExists(options)) {
            return new MdtpdbRelation(sqlContext, data.schema());
        }
        if (mode != SaveMode.Append
                && mode != SaveMode.Overwrite
                && mode != SaveMode.ErrorIfExists
                && mode != SaveMode.Ignore) {
            throw new IllegalArgumentException("Unsupported Spark SaveMode: " + mode);
        }

        String writeId = UUID.randomUUID().toString();
        MdtpdbPartitionWriter writer =
                new MdtpdbPartitionWriter(options, schema, writeId, overwrite);
        if (overwrite) {
            JavaRDD<Row> rows = data.coalesce(1).javaRDD();
            if (rows.getNumPartitions() == 0) {
                writer.call(Collections.emptyIterator());
            } else {
                rows.foreachPartition(writer);
            }
        } else {
            JavaRDD<Row> rows = data.javaRDD();
            if (rows.getNumPartitions() > 0) {
                rows.foreachPartition(writer);
            }
        }

        return new MdtpdbRelation(sqlContext, data.schema());
    }

    private static boolean tableExists(MdtpdbSinkOptions options) {
        try (MdtpdbFlightClient client = new MdtpdbFlightClient(options)) {
            return client.tableExists(options.table);
        }
    }
}
