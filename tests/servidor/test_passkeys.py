"""Chaves de acesso (passkeys): um autenticador de mentira, em Python, faz o papel do celular."""
import hashlib
import json
import os
import random
import struct

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

from conftest import ORIGEM, SENHA, ativar_2fa, conta_pronta
from meterwatt.passkeys import b64u, cbor, de_b64u
from meterwatt.seguranca import codigo_totp


def cbor_codificar(v):
    def cab(tipo, n):
        if n < 24:
            return bytes([tipo << 5 | n])
        for info, tam in ((24, 1), (25, 2), (26, 4), (27, 8)):
            if n < 1 << (8 * tam):
                return bytes([tipo << 5 | info]) + n.to_bytes(tam, "big")
        raise ValueError
    if isinstance(v, bool):
        return bytes([0xF5 if v else 0xF4])
    if isinstance(v, int):
        return cab(0, v) if v >= 0 else cab(1, -1 - v)
    if isinstance(v, bytes):
        return cab(2, len(v)) + v
    if isinstance(v, str):
        b = v.encode()
        return cab(3, len(b)) + b
    if isinstance(v, list):
        return cab(4, len(v)) + b"".join(cbor_codificar(i) for i in v)
    if isinstance(v, dict):
        return cab(5, len(v)) + b"".join(cbor_codificar(k) + cbor_codificar(i) for k, i in v.items())
    raise TypeError(v)


class Autenticador:
    """Um celular com uma chave de acesso. `origem` é a do navegador; `rp_id`, o site que ele acha que é."""

    def __init__(self, tipo="es256", origem=ORIGEM, rp_id="localhost"):
        self.tipo = tipo
        self.chave = ec.generate_private_key(ec.SECP256R1()) if tipo == "es256" else ed25519.Ed25519PrivateKey.generate()
        self.credencial = os.urandom(32)
        self.contador = 0
        self.origem, self.rp_id = origem, rp_id
        self.usuario = None

    def _cose(self):
        pub = self.chave.public_key()
        if self.tipo == "es256":
            n = pub.public_numbers()
            return {1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")}
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        return {1: 1, 3: -8, -1: 6, -2: pub.public_bytes(Encoding.Raw, PublicFormat.Raw)}

    def _dados(self, flags, com_chave=False):
        d = hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", self.contador)
        if com_chave:
            d += bytes(16) + struct.pack(">H", len(self.credencial)) + self.credencial + cbor_codificar(self._cose())
        return d

    def _cliente(self, tipo, desafio, origem=None):
        return json.dumps({"type": tipo, "challenge": desafio, "origin": origem or self.origem, "crossOrigin": False}).encode()

    def criar(self, opcoes, flags=0x45, origem=None):
        self.usuario = opcoes["user"]["id"]
        autenticador = self._dados(flags | 0x40, com_chave=True)
        atestacao = cbor_codificar({"fmt": "none", "attStmt": {}, "authData": autenticador})
        return {"id": b64u(self.credencial), "rawId": b64u(self.credencial), "type": "public-key",
                "response": {"clientDataJSON": b64u(self._cliente("webauthn.create", opcoes["challenge"], origem)),
                             "attestationObject": b64u(atestacao), "transports": ["internal", "hybrid"]}}

    def assinar(self, opcoes, flags=0x05, origem=None, avancar=True, chave=None):
        if avancar:
            self.contador += 1
        cliente = self._cliente("webauthn.get", opcoes["challenge"], origem)
        dados = self._dados(flags)
        mensagem = dados + hashlib.sha256(cliente).digest()
        chave = chave or self.chave
        assinatura = chave.sign(mensagem, ec.ECDSA(hashes.SHA256())) if isinstance(chave, ec.EllipticCurvePrivateKey) else chave.sign(mensagem)
        return {"id": b64u(self.credencial), "rawId": b64u(self.credencial), "type": "public-key",
                "response": {"clientDataJSON": b64u(cliente), "authenticatorData": b64u(dados),
                             "signature": b64u(assinatura), "userHandle": self.usuario}}


def criar_passkey(cliente, celular=None, **kw):
    celular = celular or Autenticador()
    r = cliente.post("/api/conta/passkeys/opcoes", {"senha": SENHA, **kw})
    assert r.status_code == 200, r.get_json()
    opcoes = r.get_json()
    r = cliente.post("/api/conta/passkeys", {"credencial": celular.criar(opcoes), "nome": "Celular"})
    assert r.status_code == 201, r.get_json()
    return celular


def entrar_com(novo_cliente, celular, **kw):
    c = novo_cliente()
    opcoes = c.post("/api/conta/passkey/opcoes").get_json()
    return c, c.post("/api/conta/passkey/entrar", {"credencial": celular.assinar(opcoes, **kw)})


def test_cria_chave_e_entra_sem_senha(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    r = cliente.post("/api/conta/passkeys/opcoes", {"senha": SENHA})
    opcoes = r.get_json()
    assert opcoes["rp"]["id"] == "localhost" and opcoes["authenticatorSelection"]["userVerification"] == "required"
    assert "ana@" not in opcoes["user"]["id"]          # o aparelho guarda um número aleatório, não o e-mail
    celular = Autenticador()
    assert cliente.post("/api/conta/passkeys", {"credencial": celular.criar(opcoes), "nome": "Celular"}).status_code == 201
    assert plataforma.mensageiro.ultimo_para("ana@exemplo.com.br")["assunto"] == "Chave de acesso criada na sua conta"
    lista = cliente.get("/api/conta/passkeys").get_json()["passkeys"]
    assert [p["nome"] for p in lista] == ["Celular"] and "chave_publica" not in lista[0]

    outro, r = entrar_com(novo_cliente, celular)
    assert r.status_code == 200 and r.get_json()["etapa"] == "completa", r.get_json()
    eu = outro.get("/api/conta/eu").get_json()
    assert eu["email"] == "ana@exemplo.com.br" and eu["entrou_com"] == "passkey" and eu["passkeys"] == 1
    metodos = {x["atual"]: x["metodo"] for x in outro.get("/api/conta/sessoes").get_json()["sessoes"]}
    assert metodos == {True: "passkey", False: "senha"}          # a Ana vê como cada sessão foi aberta
    assert "mw_sessao" in r.headers.get("Set-Cookie", "")


def test_ed25519_tambem_serve(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente, Autenticador("ed25519"))
    _, r = entrar_com(novo_cliente, celular)
    assert r.status_code == 200


def test_criar_chave_pede_a_senha_e_o_codigo(cliente, plataforma, relogio):
    conta_pronta(cliente, plataforma)
    assert cliente.post("/api/conta/passkeys/opcoes", {}).status_code == 403
    assert cliente.post("/api/conta/passkeys/opcoes", {"senha": "errada-errada"}).status_code == 403
    segredo, _ = ativar_2fa(cliente, relogio)
    assert cliente.post("/api/conta/passkeys/opcoes", {"senha": SENHA}).status_code == 403
    relogio.avancar(31)
    r = cliente.post("/api/conta/passkeys/opcoes", {"senha": SENHA, "codigo": codigo_totp(segredo, relogio())})
    assert r.status_code == 200


def test_sem_sessao_nao_cria_chave(novo_cliente):
    assert novo_cliente().post("/api/conta/passkeys/opcoes", {"senha": SENHA}).status_code == 401


def test_desafio_vale_uma_vez(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    c = novo_cliente()
    opcoes = c.post("/api/conta/passkey/opcoes").get_json()
    assinado = celular.assinar(opcoes)
    assert c.post("/api/conta/passkey/entrar", {"credencial": assinado}).status_code == 200
    # Repetir a mesma resposta (alguém que a gravou no caminho) não entra.
    r = novo_cliente().post("/api/conta/passkey/entrar", {"credencial": assinado})
    assert r.status_code == 400 and r.get_json()["codigo"] == "passkey_vencida"


def test_desafio_vence_em_5_minutos(cliente, novo_cliente, plataforma, relogio):
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    c = novo_cliente()
    opcoes = c.post("/api/conta/passkey/opcoes").get_json()
    relogio.avancar(301)
    assert c.post("/api/conta/passkey/entrar", {"credencial": celular.assinar(opcoes)}).get_json()["codigo"] == "passkey_vencida"


def test_pagina_falsa_nao_usa_a_chave(cliente, novo_cliente, plataforma):
    """Phishing: o navegador põe a origem verdadeira (a página falsa) no clientDataJSON, e o servidor recusa."""
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    _, r = entrar_com(novo_cliente, celular, origem="https://meterwatt-login.example")
    assert r.status_code == 400 and r.get_json()["codigo"] == "passkey_origem"
    celular.rp_id = "meterwatt-login.example"           # e uma chave de outro site também não
    _, r = entrar_com(novo_cliente, celular)
    assert r.status_code == 400 and r.get_json()["codigo"] == "passkey_origem"


def test_cadastro_de_outro_site_recusado(cliente, plataforma):
    conta_pronta(cliente, plataforma)
    opcoes = cliente.post("/api/conta/passkeys/opcoes", {"senha": SENHA}).get_json()
    r = cliente.post("/api/conta/passkeys", {"credencial": Autenticador().criar(opcoes, origem="https://outro.example")})
    assert r.status_code == 400
    assert cliente.get("/api/conta/passkeys").get_json()["passkeys"] == []


def test_exige_verificacao_da_pessoa(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    opcoes = cliente.post("/api/conta/passkeys/opcoes", {"senha": SENHA}).get_json()
    r = cliente.post("/api/conta/passkeys", {"credencial": Autenticador().criar(opcoes, flags=0x01)})   # só presença, sem PIN
    assert r.status_code == 400 and r.get_json()["codigo"] == "passkey_sem_verificacao"
    celular = criar_passkey(cliente)
    _, r = entrar_com(novo_cliente, celular, flags=0x01)
    assert r.status_code == 400 and r.get_json()["codigo"] == "passkey_sem_verificacao"


def test_assinatura_de_outra_chave_recusada(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    _, r = entrar_com(novo_cliente, celular, chave=ec.generate_private_key(ec.SECP256R1()))
    assert r.status_code == 401 and r.get_json()["codigo"] == "passkey_invalida"


def test_contador_que_volta_indica_copia(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    assert entrar_com(novo_cliente, celular)[1].status_code == 200
    assert entrar_com(novo_cliente, celular)[1].status_code == 200
    celular.contador -= 2                       # uma cópia da chave, parada num contador antigo
    _, r = entrar_com(novo_cliente, celular)
    assert r.status_code == 401 and r.get_json()["codigo"] == "passkey_suspeita"
    assert plataforma.mensageiro.ultimo_para("ana@exemplo.com.br")["assunto"] == "Uso estranho de uma chave de acesso"


def test_chave_apagada_nao_entra(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    pid = cliente.get("/api/conta/passkeys").get_json()["passkeys"][0]["id"]
    assert cliente.delete(f"/api/conta/passkeys/{pid}", {}).status_code == 403          # sem a senha, não apaga
    assert cliente.delete(f"/api/conta/passkeys/{pid}", {"senha": SENHA}).status_code == 200
    _, r = entrar_com(novo_cliente, celular)
    assert r.status_code == 401 and r.get_json()["codigo"] == "passkey_desconhecida"


def test_outra_conta_nao_ve_nem_apaga(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    criar_passkey(cliente)
    pid = cliente.get("/api/conta/passkeys").get_json()["passkeys"][0]["id"]
    bia = conta_pronta(novo_cliente(), plataforma, email="bia@exemplo.com.br")
    assert bia.get("/api/conta/passkeys").get_json()["passkeys"] == []
    assert bia.delete(f"/api/conta/passkeys/{pid}", {"senha": SENHA}).status_code == 404


def test_chave_de_outra_conta_nao_vira_da_minha(cliente, novo_cliente, plataforma):
    """A mesma credencial não pode ser cadastrada duas vezes (nem em outra conta)."""
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    da_ana = celular.usuario
    bia = conta_pronta(novo_cliente(), plataforma, email="bia@exemplo.com.br")
    opcoes = bia.post("/api/conta/passkeys/opcoes", {"senha": SENHA}).get_json()
    assert bia.post("/api/conta/passkeys", {"credencial": celular.criar(opcoes)}).status_code == 400
    celular.usuario = da_ana
    c, r = entrar_com(novo_cliente, celular)
    assert r.status_code == 200 and c.get("/api/conta/eu").get_json()["email"] == "ana@exemplo.com.br"


def test_user_handle_de_outra_conta_recusado(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    celular.usuario = b64u(os.urandom(32))
    _, r = entrar_com(novo_cliente, celular)
    assert r.status_code == 400


def test_desafio_de_cadastro_nao_serve_para_entrar(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    opcoes = cliente.post("/api/conta/passkeys/opcoes", {"senha": SENHA}).get_json()
    r = novo_cliente().post("/api/conta/passkey/entrar", {"credencial": celular.assinar(opcoes)})
    assert r.status_code == 400 and r.get_json()["codigo"] == "passkey_vencida"


def test_passkey_vale_como_duas_etapas(ambiente, relogio):
    """Com MW_EXIGIR_2FA, quem entrou pela chave usa o painel; quem entrou só com a senha, não."""
    from conftest import Cliente
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    from meterwatt.web import criar_app
    p = Plataforma(config.carregar({**ambiente, "MW_EXIGIR_2FA": "1"}), MensageiroMemoria(), relogio=relogio)
    p.publicar = lambda *a: None
    app = criar_app(p)
    ana = conta_pronta(Cliente(app), p)
    assert ana.get("/api/medidores").status_code == 403
    celular = criar_passkey(ana)
    c = Cliente(app)
    opcoes = c.post("/api/conta/passkey/opcoes").get_json()
    assert c.post("/api/conta/passkey/entrar", {"credencial": celular.assinar(opcoes)}).status_code == 200
    assert c.get("/api/medidores").status_code == 200
    p.fechar_conexao_da_thread()


def test_limite_de_pedidos_de_entrada(novo_cliente):
    c = novo_cliente()
    for _ in range(30):
        assert c.post("/api/conta/passkey/opcoes").status_code == 200
    assert c.post("/api/conta/passkey/opcoes").status_code == 429


def test_lixo_vira_400_nunca_500(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    sorteio = random.Random(7)
    c = novo_cliente()
    for i in range(120):
        opcoes = c.post("/api/conta/passkey/opcoes").get_json() if i % 4 == 0 else opcoes
        assinado = celular.assinar(opcoes, avancar=False)
        campo = sorteio.choice(["clientDataJSON", "authenticatorData", "signature", "userHandle"])
        bruto = bytearray(de_b64u(assinado["response"][campo]) or b"x")
        for _ in range(sorteio.randint(1, 6)):
            bruto[sorteio.randrange(len(bruto))] = sorteio.randrange(256)
        assinado["response"][campo] = b64u(bytes(bruto[: sorteio.randint(0, len(bruto))])) or "AA"
        r = c.post("/api/conta/passkey/entrar", {"credencial": assinado})
        assert r.status_code in (400, 401, 429), (campo, r.status_code, r.get_json())
        if r.status_code == 429:
            break
    for lixo in (None, "x", {"type": "public-key"}, {"type": "public-key", "response": {"clientDataJSON": "%%%"}}):
        assert c.post("/api/conta/passkey/entrar", {"credencial": lixo}).status_code in (400, 429)


@pytest.mark.parametrize("bruto", [b"", b"\x9f", b"\xbf", b"\x5b" + b"\xff" * 8, b"\xa1" * 50, b"\x81" * 40 + b"\x00", b"\xd8\x18\x00"])
def test_cbor_quebrado(bruto):
    from meterwatt.erros import ErroDeNegocio
    with pytest.raises(ErroDeNegocio):
        cbor(bruto)


def test_exportar_traz_as_chaves_sem_a_chave_publica(cliente, plataforma):
    conta_pronta(cliente, plataforma)
    criar_passkey(cliente)
    r = cliente.post("/api/privacidade/exportar")
    dados = json.loads(r.data)
    assert [c["nome"] for c in dados["chaves_de_acesso"]] == ["Celular"]
    assert "chave_publica" not in r.data.decode() and "credencial" not in r.data.decode()
