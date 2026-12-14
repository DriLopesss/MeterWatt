// Teste da atualização pela internet (atualizacao.h), sem ESP32.
// A assinatura de exemplo foi feita por tools/assinar_firmware.py (Python, cryptography) e é conferida aqui pela
// OpenSSL, do mesmo jeito que o medidor confere com a mbedTLS: SHA-256 do texto + ECDSA P-256 em DER.
// Rodar na raiz do repositório:
//   g++ -std=c++11 -Wall -Wextra -Werror -o /tmp/teste_atualizacao tests/firmware/teste_atualizacao.cpp -lcrypto
//   /tmp/teste_atualizacao
#include <openssl/evp.h>
#include <openssl/pem.h>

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
  CONFERE(!confere_assinatura(outro));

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
