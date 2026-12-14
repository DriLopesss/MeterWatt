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
 * (tests/firmware/teste_atualizacao.cpp): o manifesto, o SHA-256, o Base64 e a assinatura em DER virando r||s.
 * Ficam aqui (e não na mbedTLS) porque a mbedTLS 4, do núcleo ESP32 mais novo, tirou essas funções antigas.
 * A conexão, a conferência da assinatura (PSA ou mbedTLS, conforme o núcleo) e a gravação estão no .ino.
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
// "bancada": o texto das versões de teste (tools/bancada.py). É outro texto de propósito: uma assinatura de teste
// nunca confere num medidor de produção, mesmo que alguém troque as chaves por engano.
inline int textoAssinado(const Manifesto& m, char* saida, size_t tamanho, bool bancada = false) {
  return snprintf(saida, tamanho, "%s\n%s\n%lu\n%s\n", bancada ? "meterwatt-firmware-bancada" : "meterwatt-firmware",
                  m.versao, (unsigned long)m.tamanho, m.sha256);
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

// ------------------------------------------------------------- SHA-256 (FIPS 180-4)

struct Sha256 {
  uint32_t h[8];
  uint8_t bloco[64];
  uint64_t total;
  size_t usado;
};

inline uint32_t rotr(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }

inline void sha256Bloco(Sha256* s, const uint8_t* p) {
  static const uint32_t K[64] = {
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01,
      0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc,
      0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
      0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
      0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08,
      0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
      0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
  uint32_t w[64];
  for (int i = 0; i < 16; i++) w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
  for (int i = 16; i < 64; i++) {
    const uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
    const uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
    w[i] = w[i - 16] + s0 + w[i - 7] + s1;
  }
  uint32_t a = s->h[0], b = s->h[1], c = s->h[2], d = s->h[3], e = s->h[4], f = s->h[5], g = s->h[6], h = s->h[7];
  for (int i = 0; i < 64; i++) {
    const uint32_t t1 = h + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i];
    const uint32_t t2 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
    h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
  }
  s->h[0] += a; s->h[1] += b; s->h[2] += c; s->h[3] += d; s->h[4] += e; s->h[5] += f; s->h[6] += g; s->h[7] += h;
}

inline void sha256Inicio(Sha256* s) {
  static const uint32_t H0[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
  memcpy(s->h, H0, sizeof(H0));
  s->total = 0;
  s->usado = 0;
}

inline void sha256Parte(Sha256* s, const uint8_t* dados, size_t n) {
  s->total += n;
  while (n > 0) {
    size_t cabe = 64 - s->usado;
    if (cabe > n) cabe = n;
    memcpy(s->bloco + s->usado, dados, cabe);
    s->usado += cabe;
    dados += cabe;
    n -= cabe;
    if (s->usado == 64) {
      sha256Bloco(s, s->bloco);
      s->usado = 0;
    }
  }
}

inline void sha256Fim(Sha256* s, uint8_t resumo[32]) {
  const uint64_t bits = s->total * 8;
  const uint8_t um = 0x80, zero = 0;
  sha256Parte(s, &um, 1);
  while (s->usado != 56) sha256Parte(s, &zero, 1);
  uint8_t tam[8];
  for (int i = 0; i < 8; i++) tam[i] = (uint8_t)(bits >> (56 - 8 * i));
  sha256Parte(s, tam, 8);
  for (int i = 0; i < 8; i++) {
    resumo[4 * i] = (uint8_t)(s->h[i] >> 24);
    resumo[4 * i + 1] = (uint8_t)(s->h[i] >> 16);
    resumo[4 * i + 2] = (uint8_t)(s->h[i] >> 8);
    resumo[4 * i + 3] = (uint8_t)s->h[i];
  }
}

// ------------------------------------------------------------- Base64 (para o "Authorization: Basic")

inline bool base64(const char* texto, char* saida, size_t tamanho) {
  static const char A[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  const size_t n = strlen(texto);
  if (((n + 2) / 3) * 4 + 1 > tamanho) return false;
  size_t j = 0;
  for (size_t i = 0; i < n; i += 3) {
    const uint32_t v = (uint32_t)(uint8_t)texto[i] << 16 | (i + 1 < n ? (uint32_t)(uint8_t)texto[i + 1] << 8 : 0) |
                       (i + 2 < n ? (uint8_t)texto[i + 2] : 0);
    saida[j++] = A[(v >> 18) & 63];
    saida[j++] = A[(v >> 12) & 63];
    saida[j++] = i + 1 < n ? A[(v >> 6) & 63] : '=';
    saida[j++] = i + 2 < n ? A[v & 63] : '=';
  }
  saida[j] = '\0';
  return true;
}

// ------------------------------------------------------------- assinatura ECDSA: DER -> r||s (64 bytes)
// A assinatura vem em DER (SEQUENCE { INTEGER r, INTEGER s }); a API PSA quer r e s com 32 bytes cada.

inline bool lerInteiroDer(const uint8_t* d, size_t n, size_t* pos, uint8_t saida[32]) {
  if (*pos + 2 > n || d[*pos] != 0x02) return false;
  size_t tam = d[*pos + 1];
  *pos += 2;
  if (tam == 0 || tam > 33 || *pos + tam > n) return false;
  const uint8_t* v = d + *pos;
  *pos += tam;
  while (tam > 0 && *v == 0) {
    v++;
    tam--;
  }
  if (tam > 32) return false;
  memset(saida, 0, 32);
  memcpy(saida + (32 - tam), v, tam);
  return true;
}

inline bool derParaRS(const uint8_t* der, size_t n, uint8_t rs[64]) {
  if (n < 8 || der[0] != 0x30 || der[1] != n - 2) return false;
  size_t pos = 2;
  return lerInteiroDer(der, n, &pos, rs) && lerInteiroDer(der, n, &pos, rs + 32) && pos == n;
}

}  // namespace atualizacao
