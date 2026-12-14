// Teste da atualização pela internet (atualizacao.h), sem ESP32.
// A assinatura de exemplo foi feita por tools/assinar_firmware.py (Python, cryptography) e é conferida aqui pela
// OpenSSL do jeito que o medidor confere: o SHA-256 próprio do atualizacao.h, a assinatura convertida para r||s e
// o ponto público cru (65 bytes) de chave_firmware.h, como a API PSA (ou a ECDSA da mbedTLS) recebe.
// Rodar na raiz do repositório:
//   g++ -std=c++11 -Wall -Wextra -Werror -Wno-deprecated-declarations -o /tmp/teste_atualizacao
//       tests/firmware/teste_atualizacao.cpp -lcrypto
//   /tmp/teste_atualizacao
#include <openssl/bn.h>
#include <openssl/ec.h>
#include <openssl/ecdsa.h>
#include <openssl/evp.h>
#include <openssl/obj_mac.h>
#include <openssl/pem.h>
#include <openssl/sha.h>

#include <algorithm>
#include <cstdlib>
#include <vector>

#include <cstdio>
#include <cstring>

#include "../../firmware/mwatt_pzem/atualizacao.h"

static int falhas = 0;
#define CONFERE(cond)                                                    \
  do {                                                                   \
    if (!(cond)) {                                                       \
      std::printf("FALHOU linha %d: %s\n", __LINE__, #cond);             \
      falhas++;                                                          \
    }                                                                    \
  } while (0)

static const char CHAVE_PUBLICA[] =
"-----BEGIN PUBLIC KEY-----\n"
"MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEjV1bb3BjB3ryCIQQEHQz8uGPOoLO\n"
"qS06N+A8gy0j1NiMbBc8NCI1yARSbXMlEl6V3TzSYnGXIVgm3jnNg22xBA==\n"
"-----END PUBLIC KEY-----\n";

// O mesmo ponto público, cru (0x04 || X || Y), como tools/assinar_firmware.py grava em chave_firmware.h.
static const uint8_t PONTO[65] = {
    0x04, 0x8d, 0x5d, 0x5b, 0x6f, 0x70, 0x63, 0x07, 0x7a, 0xf2, 0x08, 0x84, 0x10, 0x10, 0x74, 0x33, 0xf2, 0xe1, 0x8f, 0x3a,
    0x82, 0xce, 0xa9, 0x2d, 0x3a, 0x37, 0xe0, 0x3c, 0x83, 0x2d, 0x23, 0xd4, 0xd8, 0x8c, 0x6c, 0x17, 0x3c, 0x34, 0x22, 0x35,
    0xc8, 0x04, 0x52, 0x6d, 0x73, 0x25, 0x12, 0x5e, 0x95, 0xdd, 0x3c, 0xd2, 0x62, 0x71, 0x97, 0x21, 0x58, 0x26, 0xde, 0x39,
    0xcd, 0x83, 0x6d, 0xb1, 0x04};

static const char MANIFESTO[] =
"versao=3.8.1\n"
"tamanho=1025\n"
"sha256=221741aaff7e4bc60033dd3ee6184cc33ae7129af5eb66601529dc93dc8db3da\n"
"assinatura=3046022100f3d5bef31dc665add111827c3aa3a56e69cfe481b86bf41cc2a68237146fdd27022100d2c24ec2543102698a560f30795ae0faab392c3ae3a3e6a47c90d3fa6dafaae3\n"
"caminho=/api/firmware/arquivo/3.8.1\n";

static bool confere_assinatura(const atualizacao::Manifesto& m) {
  char texto[160];
  atualizacao::textoAssinado(m, texto, sizeof(texto));
  BIO* bio = BIO_new_mem_buf(CHAVE_PUBLICA, -1);
  EVP_PKEY* chave = PEM_read_bio_PUBKEY(bio, nullptr, nullptr, nullptr);
  BIO_free(bio);
  EVP_MD_CTX* ctx = EVP_MD_CTX_new();
  bool ok = chave && EVP_DigestVerifyInit(ctx, nullptr, EVP_sha256(), nullptr, chave) == 1 &&
            EVP_DigestVerify(ctx, m.assinatura, m.tamAssinatura, reinterpret_cast<const unsigned char*>(texto), std::strlen(texto)) == 1;
  EVP_MD_CTX_free(ctx);
  EVP_PKEY_free(chave);
  return ok;
}

// Como o medidor: SHA-256 próprio do texto, assinatura em r||s e o ponto cru.
static bool confere_como_o_medidor(const atualizacao::Manifesto& m) {
  char texto[160];
  atualizacao::textoAssinado(m, texto, sizeof(texto));
  uint8_t resumo[32], rs[64];
  atualizacao::Sha256 sha;
  atualizacao::sha256Inicio(&sha);
  atualizacao::sha256Parte(&sha, reinterpret_cast<const uint8_t*>(texto), std::strlen(texto));
  atualizacao::sha256Fim(&sha, resumo);
  if (!atualizacao::derParaRS(m.assinatura, m.tamAssinatura, rs)) return false;
  EC_KEY* chave = EC_KEY_new_by_curve_name(NID_X9_62_prime256v1);
  EC_POINT* ponto = EC_POINT_new(EC_KEY_get0_group(chave));
  bool ok = EC_POINT_oct2point(EC_KEY_get0_group(chave), ponto, PONTO, sizeof(PONTO), nullptr) == 1 &&
            EC_KEY_set_public_key(chave, ponto) == 1;
  ECDSA_SIG* sig = ECDSA_SIG_new();
  ECDSA_SIG_set0(sig, BN_bin2bn(rs, 32, nullptr), BN_bin2bn(rs + 32, 32, nullptr));
  ok = ok && ECDSA_do_verify(resumo, 32, sig, chave) == 1;
  ECDSA_SIG_free(sig);
  EC_POINT_free(ponto);
  EC_KEY_free(chave);
  return ok;
}

int main() {
  using namespace atualizacao;
  // Versões: só aceita a maior; formato estrito.
  CONFERE(versaoMaior("3.8.1", "3.8.0") && versaoMaior("3.10.0", "3.9.9") && versaoMaior("4", "3.99.99"));
  CONFERE(!versaoMaior("3.8.0", "3.8.0") && !versaoMaior("3.7.9", "3.8.0") && !versaoMaior("3.8", "3.8.0"));
  CONFERE(!versaoMaior("3.8.x", "1.0") && !versaoMaior("3..8", "1.0") && !versaoMaior("3.8.", "1.0") && !versaoMaior("", "1"));
  CONFERE(!versaoMaior("1.2.3.4", "1.0") && !versaoMaior("99999.0", "1.0") && !versaoMaior("-1", "0"));

  Manifesto m;
  CONFERE(lerManifesto(MANIFESTO, &m));
  CONFERE(std::strcmp(m.versao, "3.8.1") == 0 && m.tamanho == 1025 && m.tamAssinatura == 72);
  CONFERE(std::strcmp(m.caminho, "/api/firmware/arquivo/3.8.1") == 0);
  CONFERE(confere_assinatura(m));                                     // a assinatura do Python confere aqui
  CONFERE(confere_como_o_medidor(m));                                 // e do jeito do medidor (SHA-256 próprio, r||s, ponto cru)

  // Qualquer campo mexido invalida a assinatura (ou o manifesto).
  Manifesto outro = m;
  outro.tamanho = 1026;
  CONFERE(!confere_assinatura(outro));
  outro = m;
  std::strcpy(outro.versao, "9.9.9");
  CONFERE(!confere_assinatura(outro));
  outro = m;
  outro.sha256[0] = outro.sha256[0] == 'a' ? 'b' : 'a';
  CONFERE(!confere_assinatura(outro));
  outro = m;
  outro.assinatura[10] ^= 1;
  CONFERE(!confere_assinatura(outro) && !confere_como_o_medidor(outro));
  outro = m;
  outro.tamanho = 1026;
  CONFERE(!confere_como_o_medidor(outro));

  // SHA-256 próprio igual ao da OpenSSL, em vários tamanhos e em pedaços (como chega pela rede).
  for (size_t tam : {0, 1, 55, 56, 63, 64, 65, 1000, 70001}) {
    std::vector<uint8_t> dados(tam);
    for (size_t i = 0; i < tam; i++) dados[i] = (uint8_t)(std::rand() & 0xff);
    uint8_t meu[32], deles[32];
    atualizacao::Sha256 s;
    atualizacao::sha256Inicio(&s);
    for (size_t i = 0; i < tam;) {
      const size_t parte = std::min(tam - i, (size_t)(1 + std::rand() % 700));
      atualizacao::sha256Parte(&s, dados.data() + i, parte);
      i += parte;
    }
    atualizacao::sha256Fim(&s, meu);
    SHA256(dados.data(), tam, deles);
    CONFERE(std::memcmp(meu, deles, 32) == 0);
  }

  // Base64 (RFC 4648).
  char b64[64];
  CONFERE(atualizacao::base64("", b64, sizeof(b64)) && std::strcmp(b64, "") == 0);
  CONFERE(atualizacao::base64("f", b64, sizeof(b64)) && std::strcmp(b64, "Zg==") == 0);
  CONFERE(atualizacao::base64("fo", b64, sizeof(b64)) && std::strcmp(b64, "Zm8=") == 0);
  CONFERE(atualizacao::base64("foobar", b64, sizeof(b64)) && std::strcmp(b64, "Zm9vYmFy") == 0);
  CONFERE(atualizacao::base64("mw-A1:\xff", b64, sizeof(b64)) && std::strcmp(b64, "bXctQTE6/w==") == 0);
  CONFERE(!atualizacao::base64("foobar", b64, 8));                    // não cabe: recusa em vez de cortar

  // DER -> r||s igual ao que a OpenSSL lê, e recusa DER quebrado.
  uint8_t rs[64];
  CONFERE(atualizacao::derParaRS(m.assinatura, m.tamAssinatura, rs));
  const unsigned char* p = m.assinatura;
  ECDSA_SIG* sig = d2i_ECDSA_SIG(nullptr, &p, (long)m.tamAssinatura);
  uint8_t r_esperado[32], s_esperado[32];
  BN_bn2binpad(ECDSA_SIG_get0_r(sig), r_esperado, 32);
  BN_bn2binpad(ECDSA_SIG_get0_s(sig), s_esperado, 32);
  ECDSA_SIG_free(sig);
  CONFERE(std::memcmp(rs, r_esperado, 32) == 0 && std::memcmp(rs + 32, s_esperado, 32) == 0);
  uint8_t quebrado[72];
  std::memcpy(quebrado, m.assinatura, m.tamAssinatura);
  quebrado[1] ^= 1;
  CONFERE(!atualizacao::derParaRS(quebrado, m.tamAssinatura, rs));
  CONFERE(!atualizacao::derParaRS(m.assinatura, m.tamAssinatura - 1, rs));
  const uint8_t curto[] = {0x30, 0x06, 0x02, 0x01, 0x01, 0x02, 0x01, 0x02};
  CONFERE(atualizacao::derParaRS(curto, sizeof(curto), rs) && rs[31] == 1 && rs[63] == 2 && rs[0] == 0);

  // Manifesto mal formado é recusado inteiro.
  CONFERE(!lerManifesto("versao=3.8.1\ntamanho=10\n", &m));                                        // faltam campos
  char ruim[600];
  std::snprintf(ruim, sizeof(ruim), "%s", MANIFESTO);
  std::memcpy(std::strstr(ruim, "sha256=") + 7, "ZZ", 2);
  CONFERE(!lerManifesto(ruim, &m));                                                                  // sha com letra errada
  std::snprintf(ruim, sizeof(ruim), "%s", MANIFESTO);
  std::memcpy(std::strstr(ruim, "caminho=") + 8, "http://mal.example/x", 20);
  CONFERE(!lerManifesto(ruim, &m));                                                                  // caminho de fora
  CONFERE(!lerManifesto("versao=3.8.1\ntamanho=0\nsha256=221741aaff7e4bc60033dd3ee6184cc33ae7129af5eb66601529dc93dc8db3da\n"
                        "assinatura=3046022100f3d5\ncaminho=/api/firmware/arquivo/3.8.1\n", &m));          // tamanho zero
  CONFERE(!lerManifesto("versao=3.8.1\ntamanho=99999999\nsha256=221741aaff7e4bc60033dd3ee6184cc33ae7129af5eb66601529dc93dc8db3da\n"
                        "assinatura=3046022100f3d5beef\ncaminho=/api/firmware/arquivo/3.8.1\n", &m));       // grande demais
  CONFERE(!lerManifesto("versao=3.8.1\ntamanho=10\nsha256=221741aaff7e4bc60033dd3ee6184cc33ae7129af5eb66601529dc93dc8db3da\n"
                        "assinatura=3046022100f3d5beef\ncaminho=/api/firmware/arquivo/../../x\n", &m));    // ".." no caminho
  CONFERE(lerManifesto("versao=3.8.1\r\ntamanho=10\r\nsha256=221741aaff7e4bc60033dd3ee6184cc33ae7129af5eb66601529dc93dc8db3da\r\n"
                       "assinatura=3046022100f3d5beef\r\ncaminho=/api/firmware/arquivo/3.8.1\r\noutro=ignorado\r\n", &m));  // CRLF ok

  // HTTP.
  CONFERE(lerStatus("HTTP/1.1 200 OK") == 200 && lerStatus("HTTP/1.0 204 No Content") == 204);
  CONFERE(lerStatus("HTTP/2 200") == -1 && lerStatus("lixo") == -1 && lerStatus("HTTP/1.1 2x0 OK") == -1);
  CONFERE(lerTamanhoDoCabecalho("Content-Length: 1025") == 1025 && lerTamanhoDoCabecalho("content-length:7") == 7);
  CONFERE(lerTamanhoDoCabecalho("Content-Type: x") == -1 && lerTamanhoDoCabecalho("Content-Length: -5") == -1);

  // Quando perguntar: 2 min depois de ligar; depois, a cada 6 h (contando a volta do millis()).
  CONFERE(!deveVerificar(false, 0, 60000, 0) && deveVerificar(false, 0, 120000, 0));
  CONFERE(!deveVerificar(true, 1000, 1000 + INTERVALO_MS - 1, 0) && deveVerificar(true, 1000, 1000 + INTERVALO_MS, 0));
  CONFERE(deveVerificar(true, 0xFFFFFF00u, 0xFFFFFF00u + INTERVALO_MS, 0));

  char hex[9];
  const uint8_t b[4] = {0x00, 0xab, 0x10, 0xff};
  paraHex(b, 4, hex);
  CONFERE(std::strcmp(hex, "00ab10ff") == 0);

  std::printf("teste_atualizacao: %s (%d falha(s))\n", falhas ? "FALHOU" : "ok", falhas);
  return falhas ? 1 : 0;
}
