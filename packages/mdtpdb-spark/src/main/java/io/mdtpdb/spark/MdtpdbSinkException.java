package io.mdtpdb.spark;

final class MdtpdbSinkException extends RuntimeException {
    private static final long serialVersionUID = 1L;

    MdtpdbSinkException(String message) {
        super(message);
    }

    MdtpdbSinkException(String message, Throwable cause) {
        super(message, cause);
    }
}
