// Narrow libpq ABI. A top-level Rattle slice is passed as address, length.
// Borrowed input is never retained. Only opaque libpq objects cross this boundary.
#ifdef _WIN32
#include <libpq-fe.h>
#else
#include <postgresql/libpq-fe.h>
#include <errno.h>
#include <stdlib.h>
#include <sys/stat.h>
#endif
#include <stdint.h>
#include <string.h>

static void discard_notice(void *arg, const char *text) {
    (void)arg;
    (void)text;
}

static int terminated(const uint8_t *s, size_t n) {
    return n && s[n - 1] == 0 && !memchr(s, 0, n - 1);
}

PGconn *dtf_pg_open(const uint8_t *config, size_t size) {
    if (!PQisthreadsafe() || size <= 1 || !terminated(config, size)) return NULL;
    PGconn *db = PQconnectdb((const char *)config);
    if (!db) return NULL;
    PQsetNoticeProcessor(db, discard_notice, NULL);
    if (PQstatus(db) != CONNECTION_OK || PQsetClientEncoding(db, "UTF8") != 0) {
        PQfinish(db);
        return NULL;
    }
    return db;
}

#ifndef _WIN32
static int socket_missing(const uint8_t *path) {
    struct stat info;
    return stat((const char *)path, &info) == -1 && errno == ENOENT;
}
#endif

// One libpq open, never a probe followed by a second open. The policy supplies a
// canonical single-host DSN and its corresponding Unix-domain socket pathname.
PGconn *dtf_pg_open_socket(const uint8_t *config, size_t size, const uint8_t *path, size_t path_len,
                           uint8_t *missing, size_t out_len) {
    if (out_len != 1) return NULL;
    missing[0] = 0;
    if (size <= 1 || !terminated(config, size) || path_len <= 1 || !terminated(path, path_len)) return NULL;
#ifdef _WIN32
    return NULL;
#else
    // Neither a service file nor a numeric address may redirect a socket open.
    if (!PQisthreadsafe() || getenv("PGSERVICE") || getenv("PGHOSTADDR")) return NULL;
    if (socket_missing(path)) {
        // Start a real connection, but never proceed to the authentication exchange
        // in this branch. Fail closed if the socket appeared in the meantime.
        PGconn *db = PQconnectStart((const char *)config);
        if (!db) return NULL;
        if (PQstatus(db) == CONNECTION_BAD && socket_missing(path)) missing[0] = 1;
        PQfinish(db);
        return NULL;
    }
    PGconn *db = PQconnectdb((const char *)config);
    if (!db) return NULL;
    PQsetNoticeProcessor(db, discard_notice, NULL);
    // Request UTF8 in startup parameters, not with a replayable SET statement.
    const char *encoding = PQparameterStatus(db, "client_encoding");
    if (PQstatus(db) != CONNECTION_OK || !encoding || strcmp(encoding, "UTF8") != 0) {
        PQfinish(db);
        return NULL;
    }
    return db;
#endif
}

void dtf_pg_close(PGconn *db) { PQfinish(db); }
void dtf_pg_clear(PGresult *result) { PQclear(result); }
int dtf_pg_idle(PGconn *db) { return PQtransactionStatus(db) == PQTRANS_IDLE; }
int dtf_pg_committed(PGresult *result) { return strcmp(PQcmdStatus(result), "COMMIT") == 0; }

// Parameters are tagged: byte 0 is SQL NULL, byte 1 precedes a terminated UTF-8 string.
PGresult *dtf_pg_exec(PGconn *db, const uint8_t *sql, size_t size, const uint8_t *params, size_t len) {
    if (!terminated(sql, size)) return NULL;
    const char *values[128];
    int count = 0;
    size_t i = 0;
    while (i < len) {
        if (count == 128) return NULL;
        uint8_t tag = params[i++];
        if (tag == 0) {
            values[count++] = NULL;
        } else if (tag == 1) {
            const uint8_t *end = memchr(params + i, 0, len - i);
            if (!end) return NULL;
            values[count++] = (const char *)(params + i);
            i = (size_t)(end - params) + 1;
        } else {
            return NULL;
        }
    }
    return PQexecParams(db, (const char *)sql, count, NULL, count ? values : NULL, NULL, NULL, 0);
}

int dtf_pg_status(const PGresult *result, uint8_t *state, size_t size) {
    ExecStatusType status = PQresultStatus(result);
    if (status == PGRES_TUPLES_OK) return 1;
    if (status == PGRES_COMMAND_OK) return 2;
    const char *code = PQresultErrorField(result, PG_DIAG_SQLSTATE);
    if (!code || strlen(code) != 5 || size != 5) return -1;
    memcpy(state, code, 5);
    return 0;
}

int dtf_pg_rows(const PGresult *result) { return PQntuples(result); }
int dtf_pg_columns(const PGresult *result) { return PQnfields(result); }

// Two calls: discover size, then copy exactly that many bytes. -1 = NULL, -2 = bounds.
int dtf_pg_cell(const PGresult *result, int row, int col, uint8_t *out, size_t size) {
    if (row < 0 || col < 0 || row >= PQntuples(result) || col >= PQnfields(result)) return -2;
    if (PQgetisnull(result, row, col)) return -1;
    int len = PQgetlength(result, row, col);
    if (len > 0 && size == (size_t)len) memcpy(out, PQgetvalue(result, row, col), size);
    return len;
}
