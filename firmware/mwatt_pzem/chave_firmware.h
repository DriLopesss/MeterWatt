/*
 * Chave PÚBLICA que confere as atualizações do firmware pela internet (atualizacao.h), ECDSA P-256.
 * Gerada por tools/assinar_firmware.py gerar-chave. Não é segredo: pode ficar no repositório.
 * TEM_CHAVE_FIRMWARE false = este firmware não atualiza pela internet (só pelo USB ou pelo Wi-Fi de casa).
 */
#pragma once
#include <stdint.h>

static const bool TEM_CHAVE_FIRMWARE = false;
static const uint8_t CHAVE_FIRMWARE[65] = {
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0};
