/*
 * boringssl_shim.c -- TEST ONLY: BoringSSL's ED25519_verify on OpenSSL 3's EVP, so tests/test_sdv_ota_pi5_device.py can
 * build sdv/ota/pi5/sdv_ota_verify.c with WSL's gcc and libcrypto. SHA256 is OpenSSL's own,
 * of the same form as BoringSSL's. Never built for a device: the vendor binary links BoringSSL (Android.bp).
 *
 * Returns 1 when the signature verifies, 0 otherwise, as BoringSSL's does.
 */
#include <stddef.h>
#include <stdint.h>

#include <openssl/evp.h>

int ED25519_verify(const uint8_t *message, size_t message_len, const uint8_t signature[64], const uint8_t public_key[32]);

int ED25519_verify(const uint8_t *message, size_t message_len, const uint8_t signature[64], const uint8_t public_key[32])
{
    EVP_PKEY *key = EVP_PKEY_new_raw_public_key(EVP_PKEY_ED25519, NULL, public_key, 32);
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    int ok = 0;
    if (key != NULL && ctx != NULL && EVP_DigestVerifyInit(ctx, NULL, NULL, NULL, key) == 1)
        ok = EVP_DigestVerify(ctx, signature, 64, message, message_len) == 1;
    EVP_MD_CTX_free(ctx);
    EVP_PKEY_free(key);
    return ok;
}
