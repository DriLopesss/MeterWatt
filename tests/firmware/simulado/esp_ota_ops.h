// Cabeçalho falso: marcar a versão atual como boa (sem efeito no simulado).
#pragma once
static int marcacoesFirmwareBom = 0;
inline int esp_ota_mark_app_valid_cancel_rollback() { marcacoesFirmwareBom++; return 0; }
