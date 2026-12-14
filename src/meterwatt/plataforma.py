"""Junta configuração, banco, cifra, e-mail e os serviços (contas, medidores, privacidade)."""
import os
import threading
import time
from datetime import datetime, timedelta

from . import banco
from . import mensageiro as mod_mensageiro
from .seguranca import Cofre, resumir_ip


class Plataforma:
    def __init__(self, cfg, mensageiro=None, relogio=time.time, provedor_de_pagamento=None):
        self.cfg = cfg
        self.relogio = relogio
        self.cofre = Cofre(cfg.chave_cripto)
        self.mensageiro = mensageiro or mod_mensageiro.criar(cfg)
        self._local = threading.local()
        self._limitadores = []

        conn = banco.abrir(cfg.arquivo_banco)
        banco.migrar(conn)
        conn.close()
        for sufixo in ("", "-wal", "-shm"):
            try:
                os.chmod(cfg.arquivo_banco + sufixo, 0o600)   # o banco é legível só pelo dono
            except OSError:
                pass

        self._fila_emails = None
        self.mqtt_conectado = None        # None = sem MQTT neste processo; True/False = estado da conexão
        self.ligado_em = self.agora()
        self._trava_emails = threading.Lock()

        # Trocado pelo cliente MQTT quando ele conecta (veja mqtt.py).
        self.publicar = lambda topico, mensagem: None

        # Limites de tentativas, guardados no banco (limites.py): valem depois de reiniciar o servidor.
        # Valores pensados para uma pessoa errando, não para um robô.
        self.limite_login_email = self.limitador("login_email", 5, 15 * 60)
        self.limite_login_ip = self.limitador("login_ip", 30, 15 * 60)
        self.limite_formularios_ip = self.limitador("formularios_ip", 10, 60 * 60)
        self.limite_exportar = self.limitador("exportar", 5, 60 * 60)
        self.limite_confirmacao = self.limitador("confirmacao", 5, 15 * 60)   # senha pedida de novo para ações sensíveis
        # Códigos errados da verificação em duas etapas, por conta. Não zera ao acertar a senha: sem isso, quem
        # tem a senha entra de novo a cada 4 erros e tenta o código sem fim (achado da revisão de 25/11).
        self.limite_2fa_conta = self.limitador("2fa_conta", 10, 60 * 60)
        # Links com token (confirmar e-mail, redefinir a senha, lista de espera, convite da casa), por rede. Os tokens
        # têm 256 bits e não dá para adivinhar, mas um robô testando links não precisa de resposta ilimitada.
        self.limite_links_ip = self.limitador("links_ip", 30, 15 * 60)
        # Chaves de acesso (passkeys): pedidos de entrada por rede.
        self.limite_passkey_ip = self.limitador("passkey_ip", 30, 15 * 60)

        # Senha própria por medidor: quem cria e apaga é o cliente MQTT, quando o broker
        # usa o plugin dynamic-security (veja mqtt.py). Sem ele, ninguém faz nada.
        self.credenciais = None

        from .alertas import Alertas
        from .contas import Contas
        from .detetive import Detetive
        from .economia import Economia
        from .espera import ListaDeEspera
        from .graficos import Graficos
        from .tarifas import Tarifas
        from .contas_luz import ContasDeLuz
        from .relatorios import Relatorios
        from .compartilhar import Compartilhar
        from .qualidade import Qualidade
        from .integracao import Integracao
        from .passkeys import Passkeys
        from .vigia import Vigia
        from .firmware import Firmware
        from .operacao import Operacao
        from .erros_app import ErrosDoApp
        from .vazadas import SenhasVazadas
        from .medidores import Medidores
        from .notificacoes import Notificacoes
        from .pagamentos import Pagamentos
        from .privacidade import Privacidade
        self.contas = Contas(self)
        self.medidores = Medidores(self)
        self.privacidade = Privacidade(self)
        self.alertas = Alertas(self)
        self.detetive = Detetive(self)
        self.pagamentos = Pagamentos(self, provedor_de_pagamento)
        self.espera = ListaDeEspera(self)
        self.economia = Economia(self)
        self.graficos = Graficos(self)
        self.tarifas = Tarifas(self)
        self.contas_luz = ContasDeLuz(self)
        self.relatorios = Relatorios(self)
        self.compartilhar = Compartilhar(self)
        self.qualidade = Qualidade(self)
        self.integracao = Integracao(self)
        self.passkeys = Passkeys(self)
        self.vigia = Vigia(self)
        self.firmware = Firmware(self)
        self.operacao = Operacao(self)
        self.erros_app = ErrosDoApp(self)
        self.notificacoes = Notificacoes(self)
        self.vazadas = SenhasVazadas(cfg.senhas_vazadas)

    # ------------------------------------------------------------ tempo

    def agora(self):
        return self.relogio()

    def iso(self, instante):
        if instante is None:
            return None
        return datetime.fromtimestamp(instante, self.cfg.zona).isoformat(timespec="seconds")

    def inicio_do_dia(self, instante, dias_atras=0):
        d = datetime.fromtimestamp(instante, self.cfg.zona).replace(hour=0, minute=0, second=0, microsecond=0)
        return (d - timedelta(days=dias_atras)).timestamp()

    def inicio_do_mes(self, instante):
        d = datetime.fromtimestamp(instante, self.cfg.zona)
        return d.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()

    def inicio_do_proximo_mes(self, instante):
        d = datetime.fromtimestamp(instante, self.cfg.zona).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return (d.replace(year=d.year + 1, month=1) if d.month == 12 else d.replace(month=d.month + 1)).timestamp()

    def dia_local(self, instante):
        return datetime.fromtimestamp(instante, self.cfg.zona).strftime("%Y-%m-%d")

    # ------------------------------------------------------------ banco

    def db(self):
        """Uma conexão por thread (o servidor web e o MQTT rodam em threads diferentes)."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = banco.abrir(self.cfg.arquivo_banco)
            self._local.conn = conn
        return conn

    def limitador(self, nome, maximo, janela_s):
        from .limites import LimitadorBanco
        lim = LimitadorBanco(self, nome, maximo, janela_s)
        self._limitadores.append(lim)
        return lim

    def fechar_conexao_da_thread(self):
        for lim in self._limitadores:
            lim.fechar_conexao_da_thread()
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    # Acontecimentos que o vigia soma entre todas as contas (vigia.py). "login_falhou" é contado em contas.entrar,
    # que também vê as senhas erradas de e-mails sem conta.
    VIGIADOS = {"login_2fa_bloqueado", "login_passkey_falhou", "passkey_suspeita", "pareamento_recusado"}

    def auditar(self, conn, usuario_id, evento, detalhe=None, ip=None):
        if evento in self.VIGIADOS:
            self.vigia.notar(evento)
        dados = (self.agora(), usuario_id, evento, detalhe, resumir_ip(ip) if ip else None)
        sql = "INSERT INTO auditoria (instante, usuario_id, evento, detalhe, ip_resumido) VALUES (?, ?, ?, ?, ?)"
        if conn.in_transaction:
            conn.execute(sql, dados)
        else:
            with conn:
                conn.execute(sql, dados)

    def consentimento(self, conn, usuario_id, finalidade):
        """A decisão mais recente da pessoa sobre essa finalidade."""
        linha = conn.execute(
            "SELECT aceito FROM consentimentos WHERE usuario_id = ? AND finalidade = ? "
            "ORDER BY registrado_em DESC, id DESC LIMIT 1", (usuario_id, finalidade)).fetchone()
        return bool(linha and linha["aceito"])

    def tarifa_de(self, usuario):
        return usuario["tarifa_kwh"] if usuario["tarifa_kwh"] is not None else self.cfg.tarifa_padrao

    def enviar_email(self, para, assunto, texto):
        """Manda o e-mail sem segurar o pedido. Com SMTP, a conversa com o servidor de e-mail leva centenas de
        milissegundos: se o pedido esperasse, "esqueci a senha" com um e-mail que tem conta demoraria mais que sem,
        e daria para descobrir quem tem conta pelo tempo (revisão de 08/12). Por isso vai por uma fila, numa linha
        de execução só para isso. A caixa de saída em arquivo (bancada) e a dos testes são instantâneas."""
        if getattr(self.mensageiro, "imediato", False):
            self._enviar_agora(para, assunto, texto)
            return
        with self._trava_emails:
            if self._fila_emails is None:
                import queue
                self._fila_emails = queue.Queue()
                threading.Thread(target=self._carteiro, name="meterwatt-emails", daemon=True).start()
        self._fila_emails.put((para, assunto, texto))

    def _enviar_agora(self, para, assunto, texto):
        try:
            self.mensageiro.enviar(para, assunto, texto)
        except Exception:   # um e-mail que não sai não pode derrubar o pedido
            pass

    def _carteiro(self):
        while True:
            para, assunto, texto = self._fila_emails.get()
            try:
                self._enviar_agora(para, assunto, texto)
            finally:
                self._fila_emails.task_done()

    def esperar_emails(self, tempo=10):
        """Espera a fila de e-mails esvaziar (testes e desligamento do servidor)."""
        fim = time.monotonic() + tempo
        while self._fila_emails is not None and self._fila_emails.unfinished_tasks and time.monotonic() < fim:
            time.sleep(0.01)
