// Cabeçalho falso da API PSA (o simulado não confere assinatura; teste_atualizacao.cpp confere com a OpenSSL).
#pragma once
#include <cstddef>
#include <cstdint>
typedef int32_t psa_status_t;
typedef uint32_t psa_key_id_t;
struct psa_key_attributes_t { int x; };
#define PSA_SUCCESS 0
#define PSA_KEY_ATTRIBUTES_INIT {0}
#define PSA_ECC_FAMILY_SECP_R1 0x12
#define PSA_KEY_TYPE_ECC_PUBLIC_KEY(f) (0x4100 | (f))
#define PSA_KEY_USAGE_VERIFY_HASH 0x2000
#define PSA_ALG_SHA_256 0x02000009
#define PSA_ALG_ECDSA(h) (0x06000600 | ((h) & 0xff))
inline psa_status_t psa_crypto_init() { return PSA_SUCCESS; }
inline void psa_set_key_type(psa_key_attributes_t*, int) {}
inline void psa_set_key_bits(psa_key_attributes_t*, size_t) {}
inline void psa_set_key_usage_flags(psa_key_attributes_t*, int) {}
inline void psa_set_key_algorithm(psa_key_attributes_t*, int) {}
inline psa_status_t psa_import_key(const psa_key_attributes_t*, const uint8_t*, size_t, psa_key_id_t*) { return -1; }
inline psa_status_t psa_verify_hash(psa_key_id_t, int, const uint8_t*, size_t, const uint8_t*, size_t) { return -1; }
inline psa_status_t psa_destroy_key(psa_key_id_t) { return PSA_SUCCESS; }
