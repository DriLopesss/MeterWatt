/*
 * Atualização do firmware pela internet, assinada (v3.8).
 *
 * Como funciona:
 * 1. A cada 6 horas (e logo depois de ligar), o medidor pergunta ao servidor, por HTTPS na porta 443 do mesmo
 *    endereço do MQTT, se há versão nova: GET /api/firmware/novidade?fw=<versão atual>, entrando com o próprio id
 *    e a senha própria (só medidores pareados recebem resposta; o binário nunca fica público).
 * 2. O servidor responde 204 (nada novo) ou um "manifesto" de texto:
 *        versao=3.8.1
 *        tamanho=1234567
 *        sha256=<64 letras>
 *        assinatura=<a assinatura ECDSA P-256 em hexadecimal>
 *        caminho=/api/firmware/arquivo/3.8.1
 * 3. O medidor confere a ASSINATURA do texto "meterwatt-firmware\n<versao>\n<tamanho>\n<sha256>\n" com a chave
 *    pública gravada nele (chave_firmware.h). Quem assina é a equipe, fora do servidor (tools/assinar_firmware.py):
 *    nem quem invadir o servidor consegue mandar um firmware que os medidores aceitem.
 * 4. Só aceita versão MAIOR que a atual (ninguém faz o medidor voltar para uma versão com defeito conhecido).
 * 5. Baixa o arquivo calculando o SHA-256 enquanto grava na outra metade da memória. Só troca de firmware se o
 *    tamanho e o SHA-256 baterem com o manifesto assinado; senão, descarta e continua com o atual.
 *
 * Este arquivo só tem a parte que não depende do ESP32, para ser testada no computador
 * (tests/firmware/teste_atualizacao.cpp). A conexão, a conferência da assinatura (mbedTLS) e a gravação estão no .ino.
 */
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace atualizacao {

const uint32_t INTERVALO_MS = 6UL * 60UL * 60UL * 1000UL;   // de quanto em quanto tempo pergunta
const uint32_t PRIMEIRA_MS = 2UL * 60UL * 1000UL;           // depois de ligar, espera 2 min (a conexão firmar)
const uint32_t TAMANHO_MAXIMO = 4UL * 1024UL * 1024UL;
const size_t TAM_VERSAO = 16;
const size_t TAM_ASSINATURA = 72;                           // ECDSA P-256 em DER: até 72 bytes
const size_t TAM_CAMINHO = 64;

struct Manifesto {
  char versao[TAM_VERSAO];
  uint32_t tamanho;
  char sha256[65];
  uint8_t assinatura[TAM_ASSINATURA];
  size_t tamAssinatura;
  char caminho[TAM_CAMINHO];
};

// "3.10.2" -> {3, 10, 2}. Só números e pontos, de 1 a 3 partes.
inline bool lerVersao(const char* texto, long partes[3]) {
  partes[0] = partes[1] = partes[2] = 0;
  if (texto == nullptr || *texto == '\0' || strlen(texto) >= TAM_VERSAO) return false;
  int i = 0;
  const char* p = texto;
  while (*p) {
    if (i > 2 || *p < '0' || *p > '9') return false;
    long n = 0;
    int digitos = 0;
    while (*p >= '0' && *p <= '9') {
      n = n * 10 + (*p - '0');
      if (++digitos > 4) return false;
      p++;
    }
    partes[i++] = n;
    if (*p == '.') {
      p++;
      if (*p == '\0') return false;
    } else if (*p != '\0') {
      return false;
    }
  }
  return true;
}

inline bool versaoMaior(const char* nova, const char* atual) {
  long a[3], b[3];
  if (!lerVersao(nova, a) || !lerVersao(atual, b)) return false;
  for (int i = 0; i < 3; i++) {
    if (a[i] != b[i]) return a[i] > b[i];
  }
  return false;
}

inline int valorHex(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  return -1;
}

inline bool hexMinusculo(const char* s, size_t tamanho) {
  if (strlen(s) != tamanho) return false;
  for (size_t i = 0; i < tamanho; i++) {
    if (valorHex(s[i]) < 0) return false;
  }
  return true;
}

inline bool caminhoValido(const char* c) {
  static const char PREFIXO[] = "/api/firmware/arquivo/";
  if (strncmp(c, PREFIXO, sizeof(PREFIXO) - 1) != 0 || strlen(c) >= TAM_CAMINHO) return false;
  for (const char* p = c; *p; p++) {
    const bool ok = (*p >= '0' && *p <= '9') || (*p >= 'a' && *p <= 'z') || *p == '.' || *p == '/' || *p == '-';
    if (!ok) return false;
  }
  return strstr(c, "..") == nullptr;
}

// Lê o manifesto (linhas chave=valor). Qualquer campo faltando ou fora do formato recusa tudo.
inline bool lerManifesto(const char* texto, Manifesto* m) {
  memset(m, 0, sizeof(*m));
  bool temVersao = false, temTamanho = false, temSha = false, temAssinatura = false, temCaminho = false;
  const char* linha = texto;
  while (linha && *linha) {
    const char* fim = strchr(linha, '\n');
    size_t n = fim ? (size_t)(fim - linha) : strlen(linha);
    if (n > 0 && linha[n - 1] == '\r') n--;
    char buf[200];
    if (n >= sizeof(buf)) return false;
    memcpy(buf, linha, n);
    buf[n] = '\0';
    char* igual = strchr(buf, '=');
    if (igual) {
      *igual = '\0';
      const char* chave = buf;
      const char* valor = igual + 1;
      if (strcmp(chave, "versao") == 0) {
        long p[3];
        if (!lerVersao(valor, p)) return false;
        strcpy(m->versao, valor);
        temVersao = true;
      } else if (strcmp(chave, "tamanho") == 0) {
        char* resto = nullptr;
        unsigned long t = strtoul(valor, &resto, 10);
        if (*valor == '\0' || *resto != '\0' || t == 0 || t > TAMANHO_MAXIMO) return false;
        m->tamanho = (uint32_t)t;
        temTamanho = true;
      } else if (strcmp(chave, "sha256") == 0) {
        if (!hexMinusculo(valor, 64)) return false;
        strcpy(m->sha256, valor);
        temSha = true;
      } else if (strcmp(chave, "assinatura") == 0) {
        const size_t h = strlen(valor);
        if (h < 16 || h > 2 * TAM_ASSINATURA || h % 2 != 0) return false;
        for (size_t i = 0; i < h; i += 2) {
          const int alto = valorHex(valor[i]), baixo = valorHex(valor[i + 1]);
          if (alto < 0 || baixo < 0) return false;
          m->assinatura[i / 2] = (uint8_t)(alto * 16 + baixo);
        }
        m->tamAssinatura = h / 2;
        temAssinatura = true;
      } else if (strcmp(chave, "caminho") == 0) {
        if (!caminhoValido(valor)) return false;
        strcpy(m->caminho, valor);
        temCaminho = true;
      }
    }
    linha = fim ? fim + 1 : nullptr;
  }
  return temVersao && temTamanho && temSha && temAssinatura && temCaminho;
}

// O texto que a equipe assina (e que o medidor confere).
inline int textoAssinado(const Manifesto& m, char* saida, size_t tamanho) {
  return snprintf(saida, tamanho, "meterwatt-firmware\n%s\n%lu\n%s\n", m.versao, (unsigned long)m.tamanho, m.sha256);
}

inline void paraHex(const uint8_t* dados, size_t n, char* saida) {
  static const char D[] = "0123456789abcdef";
  for (size_t i = 0; i < n; i++) {
    saida[2 * i] = D[dados[i] >> 4];
    saida[2 * i + 1] = D[dados[i] & 15];
  }
  saida[2 * n] = '\0';
}

inline bool deveVerificar(bool jaVerificou, uint32_t ultima, uint32_t agora, uint32_t ligadoDesde) {
  if (!jaVerificou) return agora - ligadoDesde >= PRIMEIRA_MS;
  return agora - ultima >= INTERVALO_MS;
}

// Lê "HTTP/1.1 200 OK" e devolve 200 (ou -1).
inline int lerStatus(const char* linha) {
  if (strncmp(linha, "HTTP/1.", 7) != 0 || strlen(linha) < 12 || linha[8] != ' ') return -1;
  int s = 0;
  for (int i = 9; i < 12; i++) {
    if (linha[i] < '0' || linha[i] > '9') return -1;
    s = s * 10 + (linha[i] - '0');
  }
  return s;
}

// Cabeçalho "Content-Length: 123" (sem diferenciar maiúsculas). Devolve -1 se a linha for outra.
inline long lerTamanhoDoCabecalho(const char* linha) {
  static const char NOME[] = "content-length:";
  for (size_t i = 0; i < sizeof(NOME) - 1; i++) {
    char c = linha[i];
    if (c >= 'A' && c <= 'Z') c = (char)(c - 'A' + 'a');
    if (c != NOME[i]) return -1;
  }
  const char* p = linha + sizeof(NOME) - 1;
  while (*p == ' ') p++;
  char* resto = nullptr;
  long n = strtol(p, &resto, 10);
  if (p == resto || n < 0) return -1;
  return n;
}

}  // namespace atualizacao
