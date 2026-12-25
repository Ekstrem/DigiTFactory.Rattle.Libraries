/* Hosted Rattle slices are (address, length). No key, token or claims in diagnostics.
 * One externally pinned public key; the only signature operation is libjose JWS verification. */
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <jansson.h>
#include <jose/b64.h>
#include <jose/cfg.h>
#include <jose/jws.h>
#include <jose/openssl.h>
#include <openssl/x509.h>

enum { MAX_TOKEN = 8192, MAX_HEADER = 512, MAX_SIGNATURE = 1024 };

static void quiet(void *misc, const char *file, int line, uint64_t error, const char *fmt, va_list args) {
    (void)misc; (void)file; (void)line; (void)error; (void)fmt; (void)args;
}

static jose_cfg_t *config(void) {
    jose_cfg_t *cfg = jose_cfg();
    if (cfg) jose_cfg_set_err_func(cfg, quiet, NULL);
    return cfg;
}

/* A single DER SubjectPublicKeyInfo from trusted configuration, not a certificate,
 * private key, remote locator, or a token-supplied key. No borrowed data survives. */
void *dtf_bearer_open(const uint8_t *der, size_t len) {
    if (!der || !len || len > 2048) return NULL;
    const unsigned char *cursor = der;
    EVP_PKEY *pk = d2i_PUBKEY(NULL, &cursor, (long)len);
    EVP_PKEY_CTX *ctx = NULL;
    json_t *key = NULL;
    jose_cfg_t *cfg = config();
    if (!cfg || !pk || cursor != der + len || EVP_PKEY_is_a(pk, "RSA") != 1 ||
        EVP_PKEY_get_bits(pk) < 2048 || EVP_PKEY_get_bits(pk) > 4096) goto done;
    ctx = EVP_PKEY_CTX_new(pk, NULL);
    if (!ctx || EVP_PKEY_public_check(ctx) != 1) goto done;
    key = jose_openssl_jwk_from_EVP_PKEY(cfg, pk);
    if (!key || json_object_set_new(key, "alg", json_string("RS256")) != 0 ||
        json_object_set_new(key, "key_ops", json_pack("[s]", "verify")) != 0) {
        json_decref(key);
        key = NULL;
    }
done:
    if (cfg) jose_cfg_decref(cfg);
    EVP_PKEY_CTX_free(ctx);
    EVP_PKEY_free(pk);
    return key;
}

void dtf_bearer_close(void *key) { json_decref((json_t *)key); }

static size_t decode(const uint8_t *src, size_t len, uint8_t *dst, size_t cap) {
    uint8_t canonical[MAX_TOKEN];
    if (!len || len > sizeof canonical) return 0;
    size_t n = jose_b64_dec_buf(src, len, dst, cap);
    if (!n || n == SIZE_MAX || n > cap || jose_b64_enc_buf(dst, n, canonical, sizeof canonical) != len ||
        memcmp(src, canonical, len) != 0) return 0;
    return n;
}

static int protected_header(const uint8_t *src, size_t len) {
    uint8_t data[MAX_HEADER];
    if (len > MAX_HEADER) return 0;
    size_t n = decode(src, len, data, sizeof data);
    if (!n) return 0;
    json_t *header = json_loadb((const char *)data, n, JSON_REJECT_DUPLICATES, NULL);
    const char *alg = json_string_value(json_object_get(header, "alg"));
    const char *typ = json_string_value(json_object_get(header, "typ"));
    /* No extensions or key selection. Jansson rejects embedded NUL by default. */
    int ok = json_object_size(header) == 2 && alg && typ &&
        strcmp(alg, "RS256") == 0 && strcmp(typ, "JWT") == 0;
    json_decref(header);
    return ok;
}

int32_t dtf_bearer_verify(void *key, const uint8_t *header, size_t hlen,
                          const uint8_t *payload, size_t plen, const uint8_t *signature, size_t slen,
                          uint8_t *out, size_t cap) {
    uint8_t sig[MAX_SIGNATURE];
    if (!key || !header || !payload || !signature || !out || !plen || plen > MAX_TOKEN ||
        slen > sizeof sig || !protected_header(header, hlen) ||
        !decode(signature, slen, sig, sizeof sig)) return 0;
    /* Pass the original, unmodified segments as a single flattened JWS. */
    int32_t result = 0;
    jose_cfg_t *cfg = config();
    json_t *jws = json_object();
    if (cfg && jws &&
        json_object_set_new(jws, "protected", json_stringn((const char *)header, hlen)) == 0 &&
        json_object_set_new(jws, "payload", json_stringn((const char *)payload, plen)) == 0 &&
        json_object_set_new(jws, "signature", json_stringn((const char *)signature, slen)) == 0 &&
        jose_jws_ver(cfg, jws, NULL, key, true)) {
        result = (int32_t)decode(payload, plen, out, cap);
    }
    json_decref(jws);
    if (cfg) jose_cfg_decref(cfg);
    return result;
}
