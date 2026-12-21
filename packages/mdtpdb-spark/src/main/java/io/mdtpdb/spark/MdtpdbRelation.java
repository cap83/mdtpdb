package io.mdtpdb.spark;

import org.apache.spark.sql.SQLContext;
import org.apache.spark.sql.sources.BaseRelation;
import org.apache.spark.sql.types.StructType;

final class MdtpdbRelation extends BaseRelation {
    private final SQLContext sqlContext;
    private final StructType schema;

    MdtpdbRelation(SQLContext sqlContext, StructType schema) {
        this.sqlContext = sqlContext;
        this.schema = schema;
    }

    @Override
    public SQLContext sqlContext() {
        return sqlContext;
    }

    @Override
    public StructType schema() {
        return schema;
    }
}
