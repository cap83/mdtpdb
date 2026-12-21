package io.mdtpdb.kafka.connect;

import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.Date;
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
import org.apache.arrow.vector.TimeMilliVector;
import org.apache.arrow.vector.TimeStampMilliVector;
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
import org.apache.arrow.vector.types.pojo.Schema;
import org.apache.kafka.connect.data.Struct;
import org.apache.kafka.connect.errors.DataException;
import org.apache.kafka.connect.sink.SinkRecord;

final class ConnectArrowConverter {
    private static final String DATE_LOGICAL = "org.apache.kafka.connect.data.Date";
    private static final String TIME_LOGICAL = "org.apache.kafka.connect.data.Time";
    private static final String TIMESTAMP_LOGICAL = "org.apache.kafka.connect.data.Timestamp";
    private static final String DECIMAL_LOGICAL = "org.apache.kafka.connect.data.Decimal";

    private ConnectArrowConverter() {
    }

    static Schema toArrowSchema(org.apache.kafka.connect.data.Schema schema) {
        if (schema == null) {
            throw new DataException(
                    "MDTPDB sink requires a value schema; configure JsonConverter with "
                            + "schemas.enable=true or use Avro/Protobuf.");
        }
        if (schema.type() != org.apache.kafka.connect.data.Schema.Type.STRUCT) {
            throw new DataException(
                    "MDTPDB sink requires a top-level Struct value, got "
                            + schema.type());
        }

        List<Field> fields = new ArrayList<>();
        for (org.apache.kafka.connect.data.Field field : schema.fields()) {
            fields.add(new Field(
                    field.name(),
                    new FieldType(true, toArrowType(field.schema()), null),
                    null));
        }
        return new Schema(fields);
    }

    private static ArrowType toArrowType(org.apache.kafka.connect.data.Schema schema) {
        String logical = schema.name();
        if (DATE_LOGICAL.equals(logical)) {
            return new ArrowType.Date(DateUnit.DAY);
        }
        if (TIME_LOGICAL.equals(logical)) {
            return new ArrowType.Time(TimeUnit.MILLISECOND, 32);
        }
        if (TIMESTAMP_LOGICAL.equals(logical)) {
            return new ArrowType.Timestamp(TimeUnit.MILLISECOND, null);
        }
        if (DECIMAL_LOGICAL.equals(logical)) {
            int precision = Integer.parseInt(schema.parameters().get("precision"));
            int scale = Integer.parseInt(schema.parameters().get("scale"));
            return new ArrowType.Decimal(precision, scale, 128);
        }

        switch (schema.type()) {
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
            case ARRAY:
            case MAP:
            case STRUCT:
                throw new DataException(
                        "MDTPDB sink does not support nested " + schema.type()
                                + " fields yet: " + schema.name());
            default:
                throw new DataException("Unsupported Connect type: " + schema.type());
        }
    }

    static void populate(
            VectorSchemaRoot root,
            org.apache.kafka.connect.data.Schema schema,
            List<SinkRecord> records) {
        for (int row = 0; row < records.size(); row++) {
            Object value = records.get(row).value();
            if (!(value instanceof Struct)) {
                throw new DataException(
                        "MDTPDB sink expected a Struct value, got "
                                + (value == null ? "null" : value.getClass().getName()));
            }
            Struct struct = (Struct) value;
            for (org.apache.kafka.connect.data.Field field : schema.fields()) {
                Object fieldValue = struct.get(field.name());
                FieldVector vector = root.getVector(field.name());
                if (fieldValue == null) {
                    vector.setNull(row);
                } else {
                    setValue(vector, field.schema(), fieldValue, row);
                }
            }
        }
        root.setRowCount(records.size());
    }

    private static void setValue(
            FieldVector vector,
            org.apache.kafka.connect.data.Schema schema,
            Object value,
            int row) {
        String logical = schema.name();
        if (DATE_LOGICAL.equals(logical)) {
            Date date = (Date) value;
            int days = (int) Instant.ofEpochMilli(date.getTime())
                    .atZone(ZoneOffset.UTC)
                    .toLocalDate()
                    .toEpochDay();
            ((DateDayVector) vector).setSafe(row, days);
            return;
        }
        if (TIME_LOGICAL.equals(logical)) {
            Date date = (Date) value;
            ((TimeMilliVector) vector).setSafe(row, (int) date.getTime());
            return;
        }
        if (TIMESTAMP_LOGICAL.equals(logical)) {
            Date date = (Date) value;
            ((TimeStampMilliVector) vector).setSafe(row, date.getTime());
            return;
        }
        if (DECIMAL_LOGICAL.equals(logical)) {
            ((DecimalVector) vector).setSafe(row, (BigDecimal) value);
            return;
        }

        switch (schema.type()) {
            case BOOLEAN:
                ((BitVector) vector).setSafe(row, (Boolean) value ? 1 : 0);
                return;
            case INT8:
                ((TinyIntVector) vector).setSafe(row, ((Number) value).byteValue());
                return;
            case INT16:
                ((SmallIntVector) vector).setSafe(row, ((Number) value).shortValue());
                return;
            case INT32:
                ((IntVector) vector).setSafe(row, ((Number) value).intValue());
                return;
            case INT64:
                ((BigIntVector) vector).setSafe(row, ((Number) value).longValue());
                return;
            case FLOAT32:
                ((Float4Vector) vector).setSafe(row, ((Number) value).floatValue());
                return;
            case FLOAT64:
                ((Float8Vector) vector).setSafe(row, ((Number) value).doubleValue());
                return;
            case STRING:
                ((VarCharVector) vector).setSafe(
                        row, value.toString().getBytes(StandardCharsets.UTF_8));
                return;
            case BYTES:
                ((VarBinaryVector) vector).setSafe(row, (byte[]) value);
                return;
            default:
                throw new DataException("Unsupported Connect type: " + schema.type());
        }
    }
}
