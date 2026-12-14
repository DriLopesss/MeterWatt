"""Painel de operação: o estado do servidor numa tela, para quem cuida dele.

Só para contas marcadas como administradoras pela linha de comando do servidor (python -m meterwatt --admin EMAIL)
e só numa sessão aberta com chave de acesso (passkey) há menos de ADMIN_SESSAO_HORAS: uma senha vazada não abre
este painel. Para quem não é administrador, a rota responde como se não existisse.

Não mostra e-mail, nome nem consumo de ninguém: só números do servidor e o id de cada medidor (que não leva ao dono).
"""
import json
import os
from urllib.parse import urlparse

from . import copia, remoto
from .erros import ErroDeNegocio
from .medidores import LIMITE_OFFLINE_S
from .vigia import REGRAS

ADMIN_SESSAO_HORAS = 12
AVISOS_DIAS = 30
MAXIMO_OFFLINE_LISTADOS = 50


class Operacao:
    def __init__(self, plataforma):
        self.p = plataforma

    # ------------------------------------------------------------ quem pode

    def conferir_acesso(self, sessao):
        conn = self.p.db()
        linha = conn.execute("SELECT admin FROM usuarios WHERE id = ?", (sessao["usuario_id"],)).fetchone()
        if not linha or not linha["admin"]:
            raise ErroDeNegocio("Não encontrado.", 404, None)     # igual a uma rota que não existe
        if sessao.get("metodo") != "passkey":
            raise ErroDeNegocio("O painel de operação só abre numa entrada com chave de acesso. Saia e entre de novo com ela.",
                                403, "precisa_passkey")
        if self.p.agora() - sessao["criada_em"] > ADMIN_SESSAO_HORAS * 3600:
            raise ErroDeNegocio(f"Esta entrada tem mais de {ADMIN_SESSAO_HORAS} horas. Saia e entre de novo com a chave de acesso.",
                                403, "precisa_passkey")

    def marcar_admin(self, email, ligar=True):
        conn = self.p.db()
        with conn:
            mudou = conn.execute("UPDATE usuarios SET admin = ? WHERE email = ?", (1 if ligar else 0, email.strip().lower())).rowcount
            if mudou:
                uid = conn.execute("SELECT id FROM usuarios WHERE email = ?", (email.strip().lower(),)).fetchone()[0]
                self.p.auditar(conn, uid, "admin_ligado" if ligar else "admin_desligado")
        if not mudou:
            raise ValueError("Nenhuma conta com esse e-mail.")

    def administradores(self):
        conn = self.p.db()
        return [dict(r) for r in conn.execute(
            "SELECT u.email, (SELECT COUNT(*) FROM passkeys k WHERE k.usuario_id = u.id) AS passkeys "
            "FROM usuarios u WHERE u.admin = 1 ORDER BY u.email")]

    # ------------------------------------------------------------ guardado pelas tarefas

    def guardar(self, chave, valor):
        conn = self.p.db()
        with conn:
            conn.execute("INSERT INTO estado_operacao (chave, valor, instante) VALUES (?, ?, ?) "
                         "ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor, instante = excluded.instante",
                         (chave, json.dumps(valor), self.p.agora()))

    def _guardado(self, conn, chave):
        linha = conn.execute("SELECT valor, instante FROM estado_operacao WHERE chave = ?", (chave,)).fetchone()
        return (json.loads(linha["valor"]), linha["instante"]) if linha else (None, None)

    def anotar_aviso(self, tipo):
        conn = self.p.db()
        with conn:
            conn.execute("INSERT INTO avisos_operacao (tipo, instante) VALUES (?, ?)", (tipo, self.p.agora()))

    # ------------------------------------------------------------ o painel

    def resumo(self, sessao):
        self.conferir_acesso(sessao)
        conn = self.p.db()
        agora = self.p.agora()
        cfg = self.p.cfg

        def horas(instante):
            return None if instante is None else round((agora - instante) / 3600, 1)

        # Medidores
        linhas = conn.execute("SELECT id, fw, ultima_mensagem, status_mqtt FROM medidores").fetchall()
        online, offline, versoes = 0, [], {}
        for m in linhas:
            idade = None if m["ultima_mensagem"] is None else agora - m["ultima_mensagem"]
            if idade is not None and idade <= LIMITE_OFFLINE_S and m["status_mqtt"] != "offline":
                online += 1
            else:
                offline.append({"id": m["id"], "fw": m["fw"], "sem_contato_s": None if idade is None else int(idade)})
            versoes[m["fw"] or "?"] = versoes.get(m["fw"] or "?", 0) + 1
        offline.sort(key=lambda o: (o["sem_contato_s"] is None, o["sem_contato_s"] or 0))

        # Firmware
        publicadas = self.p.firmware.listar()
        ativas = [f for f in publicadas if not f["retirado"]]
        mais_nova = max(ativas, key=lambda f: tuple(int(x) for x in f["versao"].split("."))) if ativas else None

        # Avisos do vigia
        avisos = [{"tipo": r["tipo"], "assunto": REGRAS.get(r["tipo"], (0, 0, r["tipo"]))[2], "quando": self.p.iso(r["instante"])}
                  for r in conn.execute("SELECT tipo, instante FROM avisos_operacao WHERE instante > ? ORDER BY instante DESC LIMIT 30",
                                        (agora - AVISOS_DIAS * 86400,))]

        # Banco e cópias
        tamanho = sum(os.path.getsize(cfg.arquivo_banco + fim) for fim in ("", "-wal") if os.path.exists(cfg.arquivo_banco + fim))
        conferencia, conferida_em = self._guardado(conn, "conferencia_banco")
        copias = copia.listar(cfg) if cfg.backup_automatico else []
        limite_copia_h = max(36, cfg.backup_horas * 3)
        externo = None
        if cfg.backup_s3_bucket:
            e = remoto.estado(cfg)
            externo = {"envio_horas": horas(e.get("ultimo_envio")), "conferencia_horas": horas(e.get("ultima_conferencia")),
                       "ultimo_erro": (e.get("ultimo_erro") or "")[:200] or None}

        pulso, pulso_em = self._guardado(conn, "pulso")
        fila = self.p._fila_emails
        return {
            "servidor": {"versao": self._versao(), "modo": cfg.modo, "ligado_ha_s": int(agora - self.p.ligado_em),
                         "mqtt": {None: "desligado", True: "conectado", False: "desconectado"}[self.p.mqtt_conectado],
                         "emails_na_fila": fila.qsize() if fila is not None else 0,
                         "pulso": None if not cfg.pulso_url else {
                             "site": urlparse(cfg.pulso_url).hostname, "ha_min": None if pulso_em is None else int((agora - pulso_em) / 60),
                             "enviado": bool(pulso and pulso["enviado"]), "motivo": pulso and pulso["motivo"]}},
            "contas": {"total": conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0],
                       "com_medidor": conn.execute("SELECT COUNT(DISTINCT usuario_id) FROM medidores").fetchone()[0]},
            "medidores": {"total": len(linhas), "online": online, "offline": len(offline),
                          "offline_lista": offline[:MAXIMO_OFFLINE_LISTADOS], "limite_offline_s": LIMITE_OFFLINE_S},
            "firmware": {"versoes": sorted(({"versao": v, "medidores": n} for v, n in versoes.items()),
                                           key=lambda x: (-x["medidores"], x["versao"])),
                         "publicadas": publicadas,
                         "mais_nova": mais_nova["versao"] if mais_nova else None,
                         "atualizados": versoes.get(mais_nova["versao"], 0) if mais_nova else None},
            "avisos": avisos, "avisos_dias": AVISOS_DIAS,
            "erros_app": self.p.erros_app.lista(),
            "banco": {"tamanho_mb": round(tamanho / 1e6, 1), "alerta_mb": cfg.banco_alerta_mb,
                      "conferencia": conferencia, "conferido_ha_h": horas(conferida_em)},
            "copias": {"automaticas": cfg.backup_automatico, "quantidade": len(copias),
                       "mais_nova_horas": horas(os.path.getmtime(copias[-1])) if copias else None,
                       "limite_horas": limite_copia_h, "externa": externo},
        }

    @staticmethod
    def _versao():
        from . import VERSAO
        return VERSAO
