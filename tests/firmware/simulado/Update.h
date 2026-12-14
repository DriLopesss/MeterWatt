// Cabeçalho falso: a gravação de firmware novo (a atualização pela internet não roda no simulado).
#pragma once
#include "arduino_falso.h"
struct UpdateFalso {
  bool begin(size_t) { return false; }
  size_t write(const uint8_t*, size_t n) { return n; }
  bool end(bool) { return false; }
  void abort() {}
  uint8_t getError() { return 0; }
} Update;
