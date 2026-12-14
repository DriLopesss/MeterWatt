// Cabeçalho falso (o simulado não confere assinatura; o teste_atualizacao.cpp confere com a OpenSSL).
#pragma once
#include <cstddef>
struct mbedtls_sha256_context { int x; };
inline void mbedtls_sha256_init(mbedtls_sha256_context*) {}
inline void mbedtls_sha256_free(mbedtls_sha256_context*) {}
inline int mbedtls_sha256_starts(mbedtls_sha256_context*, int) { return 0; }
inline int mbedtls_sha256_update(mbedtls_sha256_context*, const unsigned char*, size_t) { return 0; }
inline int mbedtls_sha256_finish(mbedtls_sha256_context*, unsigned char* s) { for (int i = 0; i < 32; i++) s[i] = 0; return 0; }
