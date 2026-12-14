#pragma once
#include <cstddef>
inline int mbedtls_base64_encode(unsigned char* d, size_t, size_t* o, const unsigned char*, size_t) { d[0] = 0; *o = 0; return 0; }
