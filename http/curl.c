// Hosted Rattle ABI: slices are pointer/size pairs. No caller buffer is retained.
#include <curl/curl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define LIMIT (1024U * 1024U)

static pthread_once_t once = PTHREAD_ONCE_INIT;
static int ready;

static void init(void) {
    if (curl_global_init(CURL_GLOBAL_DEFAULT) != CURLE_OK) return;
    const curl_version_info_data *version = curl_version_info(CURLVERSION_NOW);
    ready = version && (version->features & CURL_VERSION_SSL) && (version->features & CURL_VERSION_ASYNCHDNS);
}

int32_t dtf_http_init(void) {
    return pthread_once(&once, init) == 0 && ready;
}

typedef struct {
    CURLM *multi;
    CURL *easy;
    struct curl_slist *headers;
    uint8_t *bytes;
    size_t count, capacity;
    int attached, overflow;
} Transfer;

static size_t receive(char *src, size_t size, size_t n, void *arg) {
    Transfer *t = arg;
    if (!size || !n) return 0;
    if (n > (LIMIT - t->count) / size) {
        t->overflow = 1;
        return 0;
    }
    size_t length = size * n;
    if (t->count + length > t->capacity) {
        size_t next = t->capacity ? t->capacity : 4096;
        while (next < t->count + length) next *= 2;
        uint8_t *expanded = realloc(t->bytes, next);
        if (!expanded) return 0;
        t->bytes = expanded;
        t->capacity = next;
    }
    memcpy(t->bytes + t->count, src, length);
    t->count += length;
    return length;
}

void dtf_http_close(uint8_t *raw) {
    Transfer *t = (Transfer *)raw;
    if (!t) return;
    if (t->attached) curl_multi_remove_handle(t->multi, t->easy);
    if (t->easy) curl_easy_cleanup(t->easy);
    if (t->multi) curl_multi_cleanup(t->multi);
    curl_slist_free_all(t->headers);
    free(t->bytes);
    free(t);
}

static int header(Transfer *t, const char *line) {
    struct curl_slist *list = curl_slist_append(t->headers, line);
    if (!list) return 0;
    t->headers = list;
    return 1;
}

// Request target, credentials and CA material are length-delimited. Only the
// internal client can choose the static method and content type. No raw headers.
uint8_t *dtf_http_start(int32_t method, int32_t json, int32_t ms,
        const uint8_t *url, size_t len, const uint8_t *body, size_t size,
        const uint8_t *pem, size_t ca_len, const uint8_t *bearer, size_t n) {
    static const char *const methods[] = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"};
    if (method < 0 || method > 5 || ms < 1 || len < 9 || len > 8192 || size > LIMIT || ca_len > LIMIT || n > 8192 ||
        memcmp(url, "https://", 8) || memchr(url, 0, len) || (method < 2 && size)) return NULL;
    Transfer *t = calloc(1, sizeof(*t));
    if (!t) return NULL;
    t->multi = curl_multi_init();
    t->easy = curl_easy_init();
    if (!t->multi || !t->easy) goto fail;
    char uri[8193];
    memcpy(uri, url, len);
    uri[len] = 0;
#define SET(key, value) do { if (curl_easy_setopt(t->easy, key, value) != CURLE_OK) goto fail; } while (0)
    SET(CURLOPT_PROTOCOLS_STR, "https");
    SET(CURLOPT_DISALLOW_USERNAME_IN_URL, 1L);
    SET(CURLOPT_PROXY, "");
    SET(CURLOPT_NETRC, (long)CURL_NETRC_IGNORED);
    SET(CURLOPT_FOLLOWLOCATION, 0L);
    SET(CURLOPT_NOSIGNAL, 1L);
    SET(CURLOPT_URL, uri);
    SET(CURLOPT_PATH_AS_IS, 1L);
    SET(CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
    SET(CURLOPT_SSLVERSION, (long)CURL_SSLVERSION_TLSv1_2);
    SET(CURLOPT_SSL_VERIFYPEER, 1L);
    SET(CURLOPT_SSL_VERIFYHOST, 2L);
    SET(CURLOPT_TIMEOUT_MS, (long)ms);
    if (ca_len) {
        struct curl_blob ca = {(void *)pem, ca_len, CURL_BLOB_COPY};
        SET(CURLOPT_CAPATH, (char *)NULL);
        SET(CURLOPT_CAINFO_BLOB, &ca);
    }
    if (n) {
        char auth[8192 + sizeof("Authorization: Bearer ")] = "Authorization: Bearer ";
        const size_t prefix = sizeof("Authorization: Bearer ") - 1;
        for (size_t i = 0; i < n; ++i) {
            if (bearer[i] < 33 || bearer[i] > 126) goto fail;
            auth[prefix + i] = (char)bearer[i];
        }
        if (!header(t, auth)) goto fail;
    }
    if (method == 1) SET(CURLOPT_NOBODY, 1L);
    if ((method >= 2 && method <= 4) || size) {
        if (!header(t, "Expect:") || !header(t, json ? "Content-Type: application/json" :
                                                       "Content-Type: application/octet-stream")) goto fail;
        SET(CURLOPT_POSTFIELDSIZE_LARGE, (curl_off_t)size);
        SET(CURLOPT_COPYPOSTFIELDS, size ? (const char *)body : "");
    }
    SET(CURLOPT_CUSTOMREQUEST, methods[method]);
    SET(CURLOPT_HTTPHEADER, t->headers);
    SET(CURLOPT_WRITEFUNCTION, receive);
    SET(CURLOPT_WRITEDATA, t);
#undef SET
    if (curl_multi_add_handle(t->multi, t->easy) != CURLM_OK) goto fail;
    t->attached = 1;
    return (uint8_t *)t;
fail:
    dtf_http_close((uint8_t *)t);
    return NULL;
}

// 0 pending, 200..599 complete, negative codes classified by the Rattle side.
int32_t dtf_http_step(uint8_t *raw, int32_t wait_ms) {
    Transfer *t = (Transfer *)raw;
    int running = 0, left = 0;
    if (curl_multi_perform(t->multi, &running) != CURLM_OK) return -3;
    if (running) {
        if (wait_ms < 0 || wait_ms > 10 || curl_multi_poll(t->multi, NULL, 0, wait_ms, NULL) != CURLM_OK) return -3;
        return 0;
    }
    CURLMsg *msg = curl_multi_info_read(t->multi, &left);
    if (!msg || msg->msg != CURLMSG_DONE || msg->easy_handle != t->easy) return -3;
    if (t->overflow) return -4;
    switch (msg->data.result) {
        case CURLE_PEER_FAILED_VERIFICATION:
        case CURLE_SSL_CACERT_BADFILE: return -1;
        case CURLE_COULDNT_RESOLVE_HOST:
        case CURLE_COULDNT_CONNECT: return -2;
        case CURLE_SSL_CONNECT_ERROR: {
            long sent = -1;
            if (curl_easy_getinfo(t->easy, CURLINFO_REQUEST_SIZE, &sent) == CURLE_OK && sent == 0) return -2;
            return -3;
        }
        case CURLE_OPERATION_TIMEDOUT: return -5;
        case CURLE_OK: {
            long status = 0;
            if (curl_easy_getinfo(t->easy, CURLINFO_RESPONSE_CODE, &status) != CURLE_OK || status < 200 || status > 599) return -3;
            return (int32_t)status;
        }
        default: return -3;
    }
}

int32_t dtf_http_size(uint8_t *raw) { return (int32_t)((Transfer *)raw)->count; }

int32_t dtf_http_copy(uint8_t *raw, uint8_t *out, size_t len) {
    Transfer *t = (Transfer *)raw;
    if (t->count != len) return 0;
    if (len) memcpy(out, t->bytes, len);
    return 1;
}
