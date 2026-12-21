package io.mdtpdb.spark;

import java.io.Serializable;
import java.math.BigDecimal;
import java.sql.Timestamp;
import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import org.apache.arrow.vector.BigIntVector;
import org.apache.arrow.vector.BitVector;
import org.apache.arrow.vector.DateDayVector;
import org.apache.arrow.vector.DecimalVector;
import org.apache.arrow.vector.FieldVector;
import org.apache.arrow.vector.Float4Vector;
import org.apache.arrow.vector.Float8Vector;
import org.apache.arrow.vector.IntVector;
import org.apache.arrow.vector.SmallIntVector;
import org.apache.arrow.vector.TimeStampMicroVector;
import org.apache.arrow.vector.TinyIntVector;
import org.apache.arrow.vector.VarBinaryVector;
import org.apache.arrow.vector.VarCharVector;
import org.apache.arrow.vector.VectorSchemaRoot;
import org.apache.arrow.vector.types.DateUnit;
import org.apache.arrow.vector.types.FloatingPointPrecision;
import org.apache.arrow.vector.types.TimeUnit;
import org.apache.arrow.vector.types.pojo.ArrowType;
import org.apache.arrow.vector.types.pojo.Field;
import org.apache.arrow.vector.types.pojo.FieldType;
import org.apache.spark.sql.Row;
import org.apache.spark.sql.types.BinaryType;
import org.apache.spark.sql.types.BooleanType;
import org.apache.spark.sql.types.ByteType;
import org.apache.spark.sql.types.DataType;
import org.apache.spark.sql.types.DateType;
import org.apache.spark.sql.types.DecimalType;
import org.apache.spark.sql.types.DoubleType;
import org.apache.spark.sql.types.FloatType;
import org.apache.spark.sql.types.IntegerType;
import org.apache.spark.sql.types.LongType;
import org.apache.spark.sql.types.ShortType;
import org.apache.spark.sql.types.StringType;
import org.apache.spark.sql.types.StructField;
import org.apache.spark.sql.types.StructType;
import org.apache.spark.sql.types.TimestampNTZType;
import org.apache.spark.sql.types.TimestampType;
import org.apache.spark.unsafe.types.UTF8String;

final class MdtpdbSparkSchema implements Serializable {
    private static final long serialVersionUID = 1L;

    enum Kind {
        BOOLEAN,
        INT8,
        INT16,
        INT32,
        INT64,
        FLOAT32,
        FLOAT64,
        STRING,
        BYTES,
        DATE,
        TIMESTAMP_MICROS,
        DECIMAL
    }

    static final class FieldSpec implements Serializable {
        private static final long serialVersionUID = 1L;

        final String name;
        final Kind kind;
        final int precision;
        final int scale;

        FieldSpec(String name, Kind kind, int precision, int scale) {
            this.name = name;
            this.kind = kind;
            this.precision = precision;
            this.scale = scale;
        }
    }

    private final List<FieldSpec> fields;

    private MdtpdbSparkSchema(List<FieldSpec> fields) {
        this.fields = fields;
    }

    static MdtpdbSparkSchema from(StructType schema) {
        StructField[] sparkFields = schema.fields();
        if (sparkFields.length == 0) {
            throw new IllegalArgumentException("MDTPDB Spark sink requires at least one column");
        }
        List<FieldSpec> fields = new ArrayList<>(sparkFields.length);
        for (StructField field : sparkFields) {
            fields.add(new FieldSpec(
                    field.name(),
                    kindOf(field.dataType(), field.name()),
                    precisionOf(field.dataType()),
                    scaleOf(field.dataType())));
        }
        return new MdtpdbSparkSchema(fields);
    }

    private static Kind kindOf(DataType type, String fieldName) {
        if (type instanceof BooleanType) {
            return Kind.BOOLEAN;
        }
        if (type instanceof ByteType) {
            return Kind.INT8;
        }
        if (type instanceof ShortType) {
            return Kind.INT16;
        }
        if (type instanceof IntegerType) {
            return Kind.INT32;
        }
        if (type instanceof LongType) {
            return Kind.INT64;
        }
        if (type instanceof FloatType) {
            return Kind.FLOAT32;
        }
        if (type instanceof DoubleType) {
            return Kind.FLOAT64;
        }
        if (type instanceof StringType) {
            return Kind.STRING;
        }
        if (type instanceof BinaryType) {
            return Kind.BYTES;
        }
        if (type instanceof DateType) {
            return Kind.DATE;
        }
        if (type instanceof TimestampType || type instanceof TimestampNTZType) {
            return Kind.TIMESTAMP_MICROS;
        }
        if (type instanceof DecimalType) {
            return Kind.DECIMAL;
        }
        throw new IllegalArgumentException(
                "MDTPDB Spark sink does not support nested or complex column "
                        + fieldName + " of type " + type.simpleString());
    }

    private static int precisionOf(DataType type) {
        return type instanceof DecimalType ? ((DecimalType) type).precision() : 0;
    }

    private static int scaleOf(DataType type) {
        return type instanceof DecimalType ? ((DecimalType) type).scale() : 0;
    }

    org.apache.arrow.vector.types.pojo.Schema arrowSchema() {
        List<Field> arrowFields = new ArrayList<>(fields.size());
        for (FieldSpec field : fields) {
            arrowFields.add(new Field(
                    field.name,
                    new FieldType(true, arrowType(field), null),
                    null));
        }
        return new org.apache.arrow.vector.types.pojo.Schema(arrowFields);
    }

    private static ArrowType arrowType(FieldSpec field) {
        switch (field.kind) {
            case BOOLEAN:
                return new ArrowType.Bool();
            case INT8:
                return new ArrowType.Int(8, true);
            case INT16:
                return new ArrowType.Int(16, true);
            case INT32:
                return new ArrowType.Int(32, true);
            case INT64:
                return new ArrowType.Int(64, true);
            case FLOAT32:
                return new ArrowType.FloatingPoint(FloatingPointPrecision.SINGLE);
            case FLOAT64:
                return new ArrowType.FloatingPoint(FloatingPointPrecision.DOUBLE);
            case STRING:
                return new ArrowType.Utf8();
            case BYTES:
                return new ArrowType.Binary();
            case DATE:
                return new ArrowType.Date(DateUnit.DAY);
            case TIMESTAMP_MICROS:
                return new ArrowType.Timestamp(TimeUnit.MICROSECOND, null);
            case DECIMAL:
                return new ArrowType.Decimal(field.precision, field.scale, 128);
            default:
                throw new IllegalStateException("Unsupported Arrow kind: " + field.kind);
        }
    }

    void populate(VectorSchemaRoot root, Row row, int rowIndex) {
        for (int i = 0; i < fields.size(); i++) {
            FieldSpec field = fields.get(i);
            Object value = row.get(i);
            FieldVector vector = root.getVector(field.name);
            if (value == null) {
                vector.setNull(rowIndex);
            } else {
                setValue(vector, field, value, rowIndex);
            }
        }
    }

    private static void setValue(
            FieldVector vector,
            FieldSpec field,
            Object value,
            int rowIndex) {
        switch (field.kind) {
            case BOOLEAN:
                ((BitVector) vector).setSafe(rowIndex, (Boolean) value ? 1 : 0);
                return;
            case INT8:
                ((TinyIntVector) vector).setSafe(rowIndex, ((Number) value).byteValue());
                return;
            case INT16:
                ((SmallIntVector) vector).setSafe(rowIndex, ((Number) value).shortValue());
                return;
            case INT32:
                ((IntVector) vector).setSafe(rowIndex, ((Number) value).intValue());
                return;
            case INT64:
                ((BigIntVector) vector).setSafe(rowIndex, ((Number) value).longValue());
                return;
            case FLOAT32:
                ((Float4Vector) vector).setSafe(rowIndex, ((Number) value).floatValue());
                return;
            case FLOAT64:
                ((Float8Vector) vector).setSafe(rowIndex, ((Number) value).doubleValue());
                return;
            case STRING:
                if (value instanceof UTF8String) {
                    ((VarCharVector) vector).setSafe(
                            rowIndex,
                            ((UTF8String) value).getBytes());
                } else {
                    ((VarCharVector) vector).setSafe(
                            rowIndex,
                            value.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
                }
                return;
            case BYTES:
                ((VarBinaryVector) vector).setSafe(rowIndex, (byte[]) value);
                return;
            case DATE:
                ((DateDayVector) vector).setSafe(rowIndex, toEpochDay(value));
                return;
            case TIMESTAMP_MICROS:
                ((TimeStampMicroVector) vector).setSafe(rowIndex, toEpochMicros(value));
                return;
            case DECIMAL:
                ((DecimalVector) vector).setSafe(rowIndex, (BigDecimal) value);
                return;
            default:
                throw new IllegalStateException("Unsupported Arrow kind: " + field.kind);
        }
    }

    private static int toEpochDay(Object value) {
        if (value instanceof java.sql.Date) {
            return (int) ((java.sql.Date) value).toLocalDate().toEpochDay();
        }
        if (value instanceof LocalDate) {
            return (int) ((LocalDate) value).toEpochDay();
        }
        if (value instanceof Number) {
            return ((Number) value).intValue();
        }
        throw new IllegalArgumentException("Unsupported date value: " + value.getClass());
    }

    private static long toEpochMicros(Object value) {
        if (value instanceof Timestamp) {
            Instant instant = ((Timestamp) value).toInstant();
            return instant.getEpochSecond() * 1_000_000L + instant.getNano() / 1_000L;
        }
        if (value instanceof Instant) {
            Instant instant = (Instant) value;
            return instant.getEpochSecond() * 1_000_000L + instant.getNano() / 1_000L;
        }
        if (value instanceof LocalDateTime) {
            Instant instant = ((LocalDateTime) value).toInstant(ZoneOffset.UTC);
            return instant.getEpochSecond() * 1_000_000L + instant.getNano() / 1_000L;
        }
        if (value instanceof Number) {
            return ((Number) value).longValue();
        }
        throw new IllegalArgumentException("Unsupported timestamp value: " + value.getClass());
    }
}
