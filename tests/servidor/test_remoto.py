"""Cópia de segurança fora do servidor (remoto.py), contra um S3 de mentira completo (moto)."""
import os
import socket

import pytest

from meterwatt import config, copia, remoto

moto_server = pytest.importorskip("moto.server")


@pytest.fixture(scope="module")
def s3_falso():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
    servidor = moto_server.ThreadedMotoServer(ip_address="127.0.0.1", port=porta, verbose=False)
    servidor.start()
    yield f"http://127.0.0.1:{porta}"
    servidor.stop()


def criar_bucket(endpoint, nome):
    s3 = remoto.S3(endpoint, "us-east-1", nome, "chave-teste", "segredo-teste")
    s3._pedir("PUT", "", esperado=(200,))
    return s3


@pytest.fixture
def cfg(tmp_path, s3_falso, request):
    bucket = "mw-" + request.node.name.lower().replace("_", "-")[:40]
    criar_bucket(s3_falso, bucket)
    return config.carregar({"MW_PASTA_INSTANCIA": str(tmp_path / "instancia"), "MW_BACKUP_S3_BUCKET": bucket,
                            "MW_BACKUP_S3_ENDPOINT": s3_falso, "MW_BACKUP_S3_CHAVE_ID": "chave-teste",
                            "MW_BACKUP_S3_SEGREDO": "segredo-teste", "MW_BACKUP_S3_MANTER": "3"})


def banco_com_contas(cfg, n=2):
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    p = Plataforma(cfg, MensageiroMemoria())
    with p.db() as conn:
        for i in range(n):
            conn.execute("INSERT INTO usuarios (email, nome, senha_hash, criado_em, senha_trocada_em) VALUES (?, 'X', 'h', 0, 0)",
                         (f"u{i}@exemplo.com.br",))
    return p


def test_envia_confere_e_restaura(cfg, tmp_path):
    p = banco_com_contas(cfg, 3)
    arquivo = copia.fazer(cfg)
    nome = remoto.enviar(cfg, arquivo)
    assert nome == "meterwatt/" + os.path.basename(arquivo)
    s3 = remoto.cliente(cfg)
    lá = s3.baixar(nome)
    with open(arquivo, "rb") as f:
        assert lá == f.read()                                   # o mesmo arquivo cifrado: o provedor não lê nada
    assert b"usuarios" not in lá and b"exemplo.com.br" not in lá
    r = remoto.baixar_e_restaurar(cfg, os.path.basename(arquivo), str(tmp_path / "restaurado.db"))
    assert r["contas"] == 3
    assert remoto.conferir(cfg)["contas"] == 3
    estado = remoto.estado(cfg)
    assert estado["ultimo_envio"] and estado["ultima_conferencia"] and estado["ultimo_erro"] is None
    p.fechar_conexao_da_thread()


def test_guarda_so_as_mais_novas(cfg):
    import time
    p = banco_com_contas(cfg)
    enviados = []
    for i in range(5):
        arquivo = copia.fazer(cfg, agora=time.time() + i * 3600)
        enviados.append(remoto.enviar(cfg, arquivo))
    assert remoto.listar(cfg) == enviados[-3:]
    p.fechar_conexao_da_thread()


def test_credencial_errada_vira_erro_claro(cfg, s3_falso, monkeypatch):
    p = banco_com_contas(cfg)
    arquivo = copia.fazer(cfg)
    s3 = remoto.cliente(cfg)
    monkeypatch.setattr(remoto, "cliente", lambda c: remoto.S3(s3_falso, "us-east-1", "bucket-que-nao-existe", "x", "y"))
    with pytest.raises(remoto.ErroRemoto, match="HTTP 404"):
        remoto.enviar(cfg, arquivo)
    assert "404" in remoto.estado(cfg)["ultimo_erro"]
    p.fechar_conexao_da_thread()


def test_sem_conexao(cfg, monkeypatch):
    p = banco_com_contas(cfg)
    arquivo = copia.fazer(cfg)
    monkeypatch.setattr(remoto, "cliente", lambda c: remoto.S3("http://127.0.0.1:9", "us-east-1", "b-b-b", "x", "y", tempo=2))
    with pytest.raises(remoto.ErroRemoto, match="sem conexão"):
        remoto.enviar(cfg, arquivo)
    p.fechar_conexao_da_thread()


def test_copia_externa_com_outra_chave_nao_confere(cfg, tmp_path):
    p = banco_com_contas(cfg)
    remoto.enviar(cfg, copia.fazer(cfg))
    from dataclasses import replace
    outra = replace(cfg, chave_cripto=config.gerar_chave().encode())
    with pytest.raises(remoto.ErroRemoto, match="outra chave"):
        remoto.conferir(outra)
    p.fechar_conexao_da_thread()


def test_assinatura_bate_com_o_exemplo_da_aws():
    """Exemplo "GET Object" da documentação da AWS (Signature Version 4, examplebucket, 24/05/2013)."""
    import calendar
    s3 = remoto.S3("https://s3.amazonaws.com", "us-east-1", "examplebucket", "AKIAIOSFODNN7EXAMPLE",
                   "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", estilo="virtual")
    instante = calendar.timegm((2013, 5, 24, 0, 0, 0))
    vazio = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    cab = s3._assinar("GET", "/test.txt", {}, {"host": "examplebucket.s3.amazonaws.com", "Range": "bytes=0-9"}, vazio, instante)
    assert cab["Authorization"].endswith("Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")


@pytest.mark.parametrize("env, erro", [
    ({"MW_BACKUP_S3_BUCKET": "meu-bucket"}, "ENDPOINT"),
    ({"MW_BACKUP_S3_BUCKET": "meu-bucket", "MW_BACKUP_S3_ENDPOINT": "ftp://x", "MW_BACKUP_S3_CHAVE_ID": "a",
      "MW_BACKUP_S3_SEGREDO": "b"}, "https"),
    ({"MW_BACKUP_S3_BUCKET": "Meu_Bucket", "MW_BACKUP_S3_ENDPOINT": "https://x", "MW_BACKUP_S3_CHAVE_ID": "a",
      "MW_BACKUP_S3_SEGREDO": "b"}, "bucket"),
])
def test_configuracao_incompleta_e_recusada(tmp_path, env, erro):
    with pytest.raises(config.ConfiguracaoInvalida, match=erro):
        config.carregar({"MW_PASTA_INSTANCIA": str(tmp_path), **env})


def test_linha_de_comando(cfg, monkeypatch, capsys, s3_falso):
    from meterwatt.__main__ import main
    p = banco_com_contas(cfg, 2)
    for nome in ("MW_PASTA_INSTANCIA", "MW_BACKUP_S3_BUCKET", "MW_BACKUP_S3_ENDPOINT", "MW_BACKUP_S3_CHAVE_ID",
                 "MW_BACKUP_S3_SEGREDO"):
        monkeypatch.setenv(nome, {"MW_PASTA_INSTANCIA": cfg.pasta_instancia, "MW_BACKUP_S3_BUCKET": cfg.backup_s3_bucket,
                                  "MW_BACKUP_S3_ENDPOINT": s3_falso, "MW_BACKUP_S3_CHAVE_ID": "chave-teste",
                                  "MW_BACKUP_S3_SEGREDO": "segredo-teste"}[nome])
    assert main(["--backup"]) == 0
    assert "Enviada para fora: meterwatt/" in capsys.readouterr().out
    assert main(["--backups-externos"]) == 0
    assert capsys.readouterr().out.count(".mwbackup") == 1
    assert main(["--conferir-externo"]) == 0
    assert "2 conta(s)" in capsys.readouterr().out
    assert main(["--restaurar-externo", "ultimo"]) == 0
    assert "aberta em" in capsys.readouterr().out
    p.fechar_conexao_da_thread()


def test_falha_no_envio_avisa_pelo_vigia(cfg, monkeypatch):
    import logging
    from meterwatt.__main__ import _enviar_para_fora
    p = banco_com_contas(cfg)
    notados = []
    monkeypatch.setattr(p.vigia, "notar", notados.append)
    monkeypatch.setattr(remoto, "cliente", lambda c: remoto.S3("http://127.0.0.1:9", "us-east-1", "b-b-b", "x", "y", tempo=2))
    _enviar_para_fora(p, copia.fazer(cfg), logging.getLogger("teste"))
    assert notados == ["backup_remoto_falhou"]
    p.fechar_conexao_da_thread()


def test_vigia_cobra_a_copia_externa(cfg, monkeypatch):
    p = banco_com_contas(cfg)
    notados = []
    monkeypatch.setattr(p.vigia, "notar", notados.append)
    p.vigia.conferir_banco()
    assert "backup_remoto_falhou" in notados                     # nunca enviou
    notados.clear()
    remoto.enviar(cfg, copia.fazer(cfg))
    assert p.vigia.conferir_banco()["copia_externa_horas"] == 0.0 and notados == []
    p.fechar_conexao_da_thread()
