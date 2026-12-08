"""Chaves de acesso (passkeys, WebAuthn): entrar sem senha, com a digital, o rosto ou o PIN do aparelho.

Por que é mais seguro que senha + código:
- A chave privada nunca sai do aparelho (ou do gerenciador de senhas que a sincroniza). O servidor guarda só a
  chave pública: um vazamento do banco não dá acesso a nenhuma conta.
- O navegador amarra cada chave ao endereço do site. Uma página falsa, mesmo idêntica, não consegue usá-la
  (golpe de phishing, que derruba senha e código do autenticador, não funciona).
- A chave pede a verificação da pessoa no aparelho (digital, rosto ou PIN), então vale como duas etapas.

O que este arquivo confere (WebAuthn nível 2, "attestation: none"):
- O desafio é aleatório, de uso único e vale 5 minutos; fica no banco só como hash.
- clientDataJSON: o tipo (create/get), o desafio, a origem exata do site e que não veio de outro site.
- authenticatorData: o hash do rpId, a presença (UP) e a verificação (UV) da pessoa, e o contador de uso
  (um contador que volta para trás indica chave clonada: a entrada é recusada e a dona é avisada).
- A assinatura, com ES256, EdDSA ou RS256 (2048 bits ou mais).
- Não confere a "atestação" (de que marca é o aparelho): para um app de consumo, qualquer chave serve.

Criar ou apagar uma chave pede a senha de novo (e o código, com duas etapas) e avisa por e-mail.
"""
import base64
import hashlib
import json
import secrets
import struct
import unicodedata
from urllib.parse import urlparse

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_der_public_key

from .erros import ErroDeNegocio, NaoEncontrado
from .seguranca import chave_de_rede, resumir_navegador

ES256, EDDSA, RS256 = -7, -8, -257
VALIDADE_DESAFIO_S = 5 * 60
MAXIMO_POR_CONTA = 10
TEMPO_LIMITE_MS = 120_000
UP, UV, BE, BS, AT = 0x01, 0x04, 0x08, 0x10, 0x40


def _recusa(mensagem="Não deu para conferir a chave de acesso. Tente de novo.", status=400, codigo="passkey_invalida"):
    return ErroDeNegocio(mensagem, status, codigo)


def b64u(dados):
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode("ascii")


def de_b64u(texto, maximo=4096):
    if not isinstance(texto, str) or not texto or len(texto) > maximo * 4 // 3 + 4:
        raise _recusa()
    try:
        return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))
    except (ValueError, TypeError):
        raise _recusa() from None


# ------------------------------------------------------------ CBOR mínimo (RFC 8949): só o que a atestação usa

def cbor(dados):
    """Lê um item CBOR. Devolve (valor, bytes que sobraram). Sem tags, sem tamanhos indefinidos."""
    def ler(pos, profundidade):
        if profundidade > 8 or pos >= len(dados):
            raise _recusa()
        inicial = dados[pos]
        tipo, info = inicial >> 5, inicial & 0x1F
        pos += 1
        if info < 24:
            n = info
        elif info in (24, 25, 26, 27):
            tam = 1 << (info - 24)
            if pos + tam > len(dados):
                raise _recusa()
            n = int.from_bytes(dados[pos:pos + tam], "big")
            pos += tam
        elif tipo == 7 and info in (20, 21, 22):
            return {20: False, 21: True, 22: None}[info], pos
        else:
            raise _recusa()
        if tipo == 0:
            return n, pos
        if tipo == 1:
            return -1 - n, pos
        if tipo in (2, 3):
            if pos + n > len(dados):
                raise _recusa()
            bloco = dados[pos:pos + n]
            if tipo == 2:
                return bytes(bloco), pos + n
            try:
                return bloco.decode("utf-8"), pos + n
            except UnicodeDecodeError:
                raise _recusa() from None
        if tipo == 4:
            if n > 64:
                raise _recusa()
            itens = []
            for _ in range(n):
                v, pos = ler(pos, profundidade + 1)
                itens.append(v)
            return itens, pos
        if tipo == 5:
            if n > 64:
                raise _recusa()
            mapa = {}
            for _ in range(n):
                k, pos = ler(pos, profundidade + 1)
                if isinstance(k, (list, dict)):
                    raise _recusa()
                v, pos = ler(pos, profundidade + 1)
                mapa[k] = v
            return mapa, pos
        raise _recusa()
    valor, fim = ler(0, 0)
    return valor, dados[fim:]


def chave_cose(mapa):
    """(algoritmo, chave pública em DER) a partir de uma chave COSE (RFC 9053)."""
    if not isinstance(mapa, dict):
        raise _recusa()
    kty, alg = mapa.get(1), mapa.get(3)
    try:
        if kty == 2 and alg == ES256 and mapa.get(-1) == 1:
            x, y = mapa.get(-2), mapa.get(-3)
            if not (isinstance(x, bytes) and isinstance(y, bytes) and len(x) == len(y) == 32):
                raise _recusa()
            chave = ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()).public_key()
        elif kty == 1 and alg == EDDSA and mapa.get(-1) == 6:
            x = mapa.get(-2)
            if not (isinstance(x, bytes) and len(x) == 32):
                raise _recusa()
            chave = ed25519.Ed25519PublicKey.from_public_bytes(x)
        elif kty == 3 and alg == RS256:
            n, e = mapa.get(-1), mapa.get(-2)
            if not (isinstance(n, bytes) and isinstance(e, bytes)) or len(n) * 8 < 2048:
                raise _recusa("A chave de acesso deste aparelho é fraca demais.")
            chave = rsa.RSAPublicNumbers(int.from_bytes(e, "big"), int.from_bytes(n, "big")).public_key()
        else:
            raise _recusa("Este aparelho usa um tipo de chave que o MeterWatt não aceita.")
    except ValueError:
        raise _recusa() from None
    return alg, chave.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)


def conferir_assinatura(algoritmo, der, assinatura, mensagem):
    chave = load_der_public_key(der)
    try:
        if algoritmo == ES256 and isinstance(chave, ec.EllipticCurvePublicKey):
            chave.verify(assinatura, mensagem, ec.ECDSA(hashes.SHA256()))
        elif algoritmo == EDDSA and isinstance(chave, ed25519.Ed25519PublicKey):
            chave.verify(assinatura, mensagem)
        elif algoritmo == RS256 and isinstance(chave, rsa.RSAPublicKey):
            chave.verify(assinatura, mensagem, padding.PKCS1v15(), hashes.SHA256())
        else:
            return False
    except (InvalidSignature, ValueError):
        return False
    return True


def ler_dados_do_autenticador(dados):
    """{"rp": hash do rpId, "flags", "contador", e, com a chave nova, "credencial" e "cose"}."""
    if len(dados) < 37:
        raise _recusa()
    r = {"rp": dados[:32], "flags": dados[32], "contador": struct.unpack(">I", dados[33:37])[0]}
    if r["flags"] & AT:
        if len(dados) < 55:
            raise _recusa()
        tamanho = struct.unpack(">H", dados[53:55])[0]
        if not 16 <= tamanho <= 1023 or len(dados) < 55 + tamanho:
            raise _recusa()
        r["credencial"] = dados[55:55 + tamanho]
        r["cose"], _resto = cbor(dados[55 + tamanho:])     # o resto seriam extensões, que não usamos
    return r


class Passkeys:
    def __init__(self, plataforma):
        self.p = plataforma

    # ------------------------------------------------------------ apoio

    def site(self, origem_do_pedido):
        """(rpId, origens aceitas). Em produção, só o endereço público. Fora dela (bancada, testes), também o endereço
        pelo qual a página foi aberta: localhost e 127.0.0.1 são lugares diferentes para o navegador."""
        cfg = self.p.cfg
        if cfg.producao or not origem_do_pedido:
            return urlparse(cfg.origem_publica).hostname, {cfg.origem_publica}
        origem = origem_do_pedido.rstrip("/")
        return urlparse(origem).hostname, {origem, cfg.origem_publica}

    def _novo_desafio(self, conn, finalidade, uid=None):
        agora = self.p.agora()
        desafio = secrets.token_bytes(32)
        conn.execute("DELETE FROM desafios_webauthn WHERE expira_em < ?", (agora,))
        if uid is not None:      # um pedido de cada vez por conta
            conn.execute("DELETE FROM desafios_webauthn WHERE usuario_id = ? AND finalidade = ?", (uid, finalidade))
        conn.execute("INSERT INTO desafios_webauthn (desafio_hash, usuario_id, finalidade, expira_em) VALUES (?, ?, ?, ?)",
                     (hashlib.sha256(desafio).hexdigest(), uid, finalidade, agora + VALIDADE_DESAFIO_S))
        return b64u(desafio)

    def _gastar_desafio(self, conn, cliente, tipo, finalidade, origens, uid=None):
        """Confere o clientDataJSON e gasta o desafio (uso único). Devolve o hash do clientDataJSON."""
        try:
            dados = json.loads(cliente.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise _recusa() from None
        if not isinstance(dados, dict) or dados.get("type") != tipo or not isinstance(dados.get("challenge"), str):
            raise _recusa()
        if not isinstance(dados.get("origin"), str) or dados["origin"] not in origens or dados.get("crossOrigin") is True:
            raise _recusa("A chave de acesso foi usada fora do endereço do MeterWatt.", 400, "passkey_origem")
        desafio = de_b64u(dados["challenge"], 64)
        with conn:
            apagados = conn.execute(
                "DELETE FROM desafios_webauthn WHERE desafio_hash = ? AND finalidade = ? AND expira_em >= ? AND "
                "(usuario_id IS ? OR usuario_id = ?)",
                (hashlib.sha256(desafio).hexdigest(), finalidade, self.p.agora(), uid, uid)).rowcount
        if apagados != 1:
            raise _recusa("O pedido venceu. Tente de novo.", 400, "passkey_vencida")
        return hashlib.sha256(cliente).digest()

    def _conferir_flags(self, autenticador, rp_id):
        if not secrets.compare_digest(autenticador["rp"], hashlib.sha256(rp_id.encode()).digest()):
            raise _recusa("A chave de acesso é de outro site.", 400, "passkey_origem")
        if not autenticador["flags"] & UP or not autenticador["flags"] & UV:
            raise _recusa("O aparelho não confirmou que era você (digital, rosto ou PIN). Tente de novo.", 400, "passkey_sem_verificacao")

    # ------------------------------------------------------------ criar (na tela Segurança)

    def opcoes_de_cadastro(self, sessao, dados, origem_do_pedido, ip=None):
        conn = self.p.db()
        uid = sessao["usuario_id"]
        dados = dados or {}
        with conn:
            u = self.p.privacidade._confirmar_identidade(conn, uid, dados.get("senha"), dados.get("codigo"))
            if conn.execute("SELECT COUNT(*) FROM passkeys WHERE usuario_id = ?", (uid,)).fetchone()[0] >= MAXIMO_POR_CONTA:
                raise ErroDeNegocio(f"Já há {MAXIMO_POR_CONTA} chaves de acesso. Apague uma que não usa mais.", 400)
            identificador = u["webauthn_id"]
            if not identificador:
                # Um número aleatório por conta (nada do e-mail): é o que o aparelho guarda para dizer de quem é a chave.
                identificador = b64u(secrets.token_bytes(32))
                conn.execute("UPDATE usuarios SET webauthn_id = ? WHERE id = ?", (identificador, uid))
            desafio = self._novo_desafio(conn, "cadastro", uid)
            ja_tem = [r["credencial_id"] for r in conn.execute("SELECT credencial_id FROM passkeys WHERE usuario_id = ?", (uid,))]
        rp_id, _ = self.site(origem_do_pedido)
        return {
            "challenge": desafio,
            "rp": {"id": rp_id, "name": "MeterWatt"},
            "user": {"id": identificador, "name": u["email"], "displayName": u["nome"]},
            "pubKeyCredParams": [{"type": "public-key", "alg": a} for a in (ES256, EDDSA, RS256)],
            "excludeCredentials": [{"type": "public-key", "id": c} for c in ja_tem],
            "authenticatorSelection": {"residentKey": "required", "requireResidentKey": True, "userVerification": "required"},
            "attestation": "none",
            "timeout": TEMPO_LIMITE_MS,
        }

    def cadastrar(self, sessao, dados, origem_do_pedido, agente=None, ip=None):
        dados = dados or {}
        credencial = dados.get("credencial")
        if not isinstance(credencial, dict) or credencial.get("type") != "public-key" or not isinstance(credencial.get("response"), dict):
            raise _recusa()
        resposta = credencial["response"]
        conn = self.p.db()
        uid = sessao["usuario_id"]
        rp_id, origens = self.site(origem_do_pedido)
        self._gastar_desafio(conn, de_b64u(resposta.get("clientDataJSON")), "webauthn.create", "cadastro", origens, uid)
        atestacao, _ = cbor(de_b64u(resposta.get("attestationObject"), 8192))
        if not isinstance(atestacao, dict) or not isinstance(atestacao.get("authData"), bytes):
            raise _recusa()
        autenticador = ler_dados_do_autenticador(atestacao["authData"])
        self._conferir_flags(autenticador, rp_id)
        if "credencial" not in autenticador:
            raise _recusa()
        if de_b64u(credencial.get("id"), 1024) != autenticador["credencial"]:
            raise _recusa()
        algoritmo, der = chave_cose(autenticador["cose"])
        id_texto = b64u(autenticador["credencial"])
        transportes = [t for t in (resposta.get("transports") or []) if isinstance(t, str) and t.isalnum()][:6] \
            if isinstance(resposta.get("transports"), list) else []
        # Sem caracteres de controle nem de direção do texto: o nome vai no e-mail para a dona (revisão de 08/12).
        nome = "".join(ch for ch in str(dados.get("nome") or "") if unicodedata.category(ch)[0] != "C")
        nome = " ".join(nome.split())[:40] or resumir_navegador(agente) or "Chave de acesso"
        agora = self.p.agora()
        with conn:
            if conn.execute("SELECT 1 FROM passkeys WHERE credencial_id = ?", (id_texto,)).fetchone():
                raise ErroDeNegocio("Essa chave de acesso já está cadastrada.", 400)
            if conn.execute("SELECT COUNT(*) FROM passkeys WHERE usuario_id = ?", (uid,)).fetchone()[0] >= MAXIMO_POR_CONTA:
                raise ErroDeNegocio(f"Já há {MAXIMO_POR_CONTA} chaves de acesso. Apague uma que não usa mais.", 400)
            conn.execute(
                "INSERT INTO passkeys (usuario_id, credencial_id, chave_publica, algoritmo, contador, nome, transportes, "
                "sincronizada, criada_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (uid, id_texto, der, algoritmo, autenticador["contador"], nome, ",".join(transportes),
                 1 if autenticador["flags"] & BS else 0, agora))
            self.p.auditar(conn, uid, "passkey_criada", nome, ip)
        u = conn.execute("SELECT email, nome FROM usuarios WHERE id = ?", (uid,)).fetchone()
        self.p.enviar_email(u["email"], "Chave de acesso criada na sua conta", (
            f"Olá, {u['nome']}.\n\nUma chave de acesso (\"{nome}\") foi criada na sua conta do MeterWatt. Com ela, dá para "
            "entrar sem a senha, com a digital, o rosto ou o PIN do aparelho.\n\nSe não foi você, apague a chave em "
            "Conta > Segurança e troque a senha.\n\nEquipe MeterWatt\n"))
        return self.listar(sessao)

    def listar(self, sessao):
        conn = self.p.db()
        return {"passkeys": [{"id": r["id"], "nome": r["nome"], "criada_em": self.p.iso(r["criada_em"]),
                              "ultimo_uso": self.p.iso(r["ultimo_uso"]) if r["ultimo_uso"] else None,
                              "sincronizada": bool(r["sincronizada"])}
                             for r in conn.execute("SELECT * FROM passkeys WHERE usuario_id = ? ORDER BY criada_em",
                                                   (sessao["usuario_id"],))],
                "maximo": MAXIMO_POR_CONTA}

    def apagar(self, sessao, pid, dados, ip=None):
        conn = self.p.db()
        uid = sessao["usuario_id"]
        dados = dados or {}
        with conn:
            u = self.p.privacidade._confirmar_identidade(conn, uid, dados.get("senha"), dados.get("codigo"))
            r = conn.execute("SELECT nome FROM passkeys WHERE id = ? AND usuario_id = ?", (pid, uid)).fetchone()
            if not r:
                raise NaoEncontrado("Chave de acesso não encontrada.")
            conn.execute("DELETE FROM passkeys WHERE id = ?", (pid,))
            self.p.auditar(conn, uid, "passkey_apagada", r["nome"], ip)
        self.p.enviar_email(u["email"], "Chave de acesso apagada da sua conta", (
            f"Olá, {u['nome']}.\n\nA chave de acesso \"{r['nome']}\" foi apagada da sua conta do MeterWatt e não serve mais "
            "para entrar.\n\nSe não foi você, troque a senha agora.\n\nEquipe MeterWatt\n"))
        return self.listar(sessao)

    # ------------------------------------------------------------ entrar (tela de entrada, sem sessão)

    def opcoes_de_entrada(self, origem_do_pedido, ip=None):
        agora = self.p.agora()
        espera = self.p.limite_passkey_ip.esgotado(chave_de_rede(ip), agora)
        if espera:
            raise ErroDeNegocio("Muitas tentativas. Tente de novo em alguns minutos.", 429, "muitas_tentativas")
        self.p.limite_passkey_ip.registrar(chave_de_rede(ip), agora)
        conn = self.p.db()
        with conn:
            desafio = self._novo_desafio(conn, "entrada")
        rp_id, _ = self.site(origem_do_pedido)
        # Sem lista de chaves: o aparelho mostra as que tem para este site (ninguém descobre se um e-mail tem conta).
        return {"challenge": desafio, "rpId": rp_id, "timeout": TEMPO_LIMITE_MS, "userVerification": "required",
                "allowCredentials": []}

    def entrar(self, dados, origem_do_pedido, ip=None):
        """Confere a assinatura. Devolve a linha do usuário (quem chama cria a sessão)."""
        credencial = (dados or {}).get("credencial")
        if not isinstance(credencial, dict) or credencial.get("type") != "public-key" or not isinstance(credencial.get("response"), dict):
            raise _recusa()
        resposta = credencial["response"]
        conn = self.p.db()
        rp_id, origens = self.site(origem_do_pedido)
        id_texto = b64u(de_b64u(credencial.get("id"), 1024))
        cliente = de_b64u(resposta.get("clientDataJSON"))
        bruto = de_b64u(resposta.get("authenticatorData"))
        assinatura = de_b64u(resposta.get("signature"), 1024)
        hash_cliente = self._gastar_desafio(conn, cliente, "webauthn.get", "entrada", origens)
        chave = conn.execute("SELECT * FROM passkeys WHERE credencial_id = ?", (id_texto,)).fetchone()
        if not chave:
            raise _recusa("Essa chave de acesso não está cadastrada em nenhuma conta (talvez tenha sido apagada). "
                          "Entre com a senha.", 401, "passkey_desconhecida")
        u = conn.execute("SELECT * FROM usuarios WHERE id = ?", (chave["usuario_id"],)).fetchone()
        dono = resposta.get("userHandle")
        if dono and (not u["webauthn_id"] or not secrets.compare_digest(str(dono).encode("utf-8", "replace"), u["webauthn_id"].encode())):
            raise _recusa()
        autenticador = ler_dados_do_autenticador(bruto)
        self._conferir_flags(autenticador, rp_id)
        if not conferir_assinatura(chave["algoritmo"], chave["chave_publica"], assinatura, bruto + hash_cliente):
            with conn:
                self.p.auditar(conn, u["id"], "login_passkey_falhou", chave["nome"], ip)
            raise _recusa("A assinatura da chave de acesso não confere.", 401, "passkey_invalida")
        novo, antigo = autenticador["contador"], chave["contador"]
        if (novo or antigo) and novo <= antigo:
            # Contador que não andou: pode ser uma cópia da chave. Recusa e avisa a dona.
            with conn:
                self.p.auditar(conn, u["id"], "passkey_suspeita", chave["nome"], ip)
            self.p.enviar_email(u["email"], "Uso estranho de uma chave de acesso", (
                f"Olá, {u['nome']}.\n\nAlguém tentou entrar na sua conta do MeterWatt com a chave de acesso \"{chave['nome']}\", "
                "mas o contador dela voltou para trás, o que costuma indicar uma cópia da chave. A entrada foi recusada.\n\n"
                "Se o aparelho dessa chave não está com você, apague a chave em Conta > Segurança.\n\nEquipe MeterWatt\n"))
            raise _recusa("Essa chave de acesso foi recusada por segurança. Entre com a senha.", 401, "passkey_suspeita")
        if not u["email_confirmado_em"]:
            raise ErroDeNegocio("Confirme o seu e-mail antes de entrar.", 403, "email_nao_confirmado")
        with conn:
            conn.execute("UPDATE passkeys SET contador = ?, ultimo_uso = ?, sincronizada = ? WHERE id = ?",
                         (novo, self.p.agora(), 1 if autenticador["flags"] & BS else 0, chave["id"]))
        # O limite por rede não zera ao entrar: com uma chave própria, dava para fazer 29 pedidos, entrar e repetir.
        return u

    def exportar(self, conn, uid):
        return [{"nome": r["nome"], "criada_em": self.p.iso(r["criada_em"]),
                 "ultimo_uso": self.p.iso(r["ultimo_uso"]) if r["ultimo_uso"] else None}
                for r in conn.execute("SELECT nome, criada_em, ultimo_uso FROM passkeys WHERE usuario_id = ?", (uid,))]
