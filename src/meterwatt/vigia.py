"""Vigia: avisa quem opera o servidor quando algo foge do normal, somando todas as contas.

A dona de cada conta já recebe os avisos dela (navegador novo, códigos errados, chave de acesso copiada). O que
ninguém via era o conjunto: um robô testando senhas vazadas em centenas de contas erra uma ou duas vezes em cada,
e nenhuma conta sozinha chama atenção. Aqui cada acontecimento suspeito é contado (na tabela `tentativas`, como
os limites) e, passando do normal, sai um e-mail para MW_EMAIL_SEGURANCA (sem ele, só o registro do servidor).

- No máximo um e-mail do mesmo tipo a cada 6 horas.
- O e-mail não leva e-mail, nome nem endereço de ninguém: só o que aconteceu, quantas vezes e o que fazer.
- O envio vai pela fila de e-mails (plataforma.enviar_email): um servidor de e-mail lento não segura o pedido.
"""
import logging

log = logging.getLogger("meterwatt.vigia")

AVISO_A_CADA_S = 6 * 3600

# tipo: (quantas vezes, em quantos segundos, assunto, o que aconteceu e o que fazer)
REGRAS = {
    "login_falhou": (100, 15 * 60, "Muitas senhas erradas em pouco tempo", (
        "Somando todas as contas, houve {n} entradas com senha errada em {janela}. Costuma ser um robô testando senhas "
        "vazadas de outros sites. Os limites por e-mail e por rede continuam valendo.\n\nO que olhar: o registro do servidor e "
        "se as recusas vêm de poucas redes (dá para bloquear no Caddy ou no firewall). Vale ligar MW_EXIGIR_2FA se continuar.")),
    "login_2fa_bloqueado": (3, 3600, "Contas com a verificação em duas etapas bloqueada", (
        "{n} contas tiveram a verificação em duas etapas bloqueada em {janela}: alguém acertou a senha delas e errou o código "
        "muitas vezes. As donas já foram avisadas por e-mail.\n\nO que olhar: se as senhas dessas contas podem ter vazado juntas.")),
    "login_passkey_falhou": (10, 3600, "Assinaturas de chave de acesso erradas", (
        "Houve {n} tentativas de entrar com chave de acesso com assinatura errada em {janela}. Um aparelho de verdade não "
        "erra a assinatura: alguém está montando as respostas à mão.")),
    "passkey_suspeita": (1, 24 * 3600, "Chave de acesso possivelmente copiada", (
        "Uma chave de acesso foi usada com o contador voltando para trás ({n} vez(es) em {janela}), o que costuma indicar uma "
        "cópia da chave. A entrada foi recusada e a dona foi avisada.")),
    "pareamento_recusado": (20, 3600, "Muitos pareamentos recusados", (
        "{n} pedidos de pareamento foram recusados em {janela} (o medidor já era de outra conta). Pode ser alguém usando a "
        "senha de provisão para tentar pegar medidores alheios.\n\nO que olhar: o registro do broker MQTT.")),
    "csp": (50, 15 * 60, "O navegador bloqueou scripts no site", (
        "Os navegadores mandaram {n} avisos de bloqueio da CSP em {janela}. Pode ser uma extensão de navegador, mas também "
        "uma tentativa de injetar script no site.\n\nO que olhar: as linhas \"CSP bloqueou\" do registro do servidor.")),
    "banco_com_defeito": (1, 24 * 3600, "O banco de dados tem um defeito", (
        "A conferência diária do banco (PRAGMA quick_check) encontrou um problema. O site pode continuar funcionando, "
        "mas os dados correm risco.\n\nO que fazer: tire uma cópia agora (python -m meterwatt --backup), teste a restauração "
        "da cópia mais nova e veja as linhas \"Banco:\" do registro do servidor.")),
    "banco_grande": (1, 24 * 3600, "O banco de dados está ficando grande", (
        "O arquivo do banco passou de MW_BANCO_ALERTA_MB. Confira o espaço livre no disco do servidor e o tamanho das cópias "
        "de segurança.\n\nO que olhar: as linhas \"Banco:\" do registro do servidor (o tamanho de cada parte).")),
    "backup_atrasado": (1, 24 * 3600, "A cópia de segurança está atrasada", (
        "A cópia de segurança mais nova está mais velha do que deveria (ou não existe). Sem ela, um problema no servidor leva os "
        "dados.\n\nO que olhar: as linhas \"Falha nas tarefas\" do registro e o espaço livre em disco.")),
    "backup_remoto_falhou": (1, 6 * 3600, "A cópia de segurança não chegou ao armazenamento externo", (
        "O envio da cópia para fora do servidor (ou o teste semanal de restauração dela) falhou. Enquanto isso, as cópias "
        "só existem no próprio servidor.\n\nO que olhar: as linhas \"Cópia externa\" e \"NÃO foi para fora\" do registro "
        "e o arquivo backup-remoto.json na pasta de dados (o último erro). Teste com: python -m meterwatt --conferir-externo")),
    "erros_app": (30, 3600, "O app está dando erro no navegador das pessoas", (
        "Chegaram {n} erros de JavaScript do app em {janela}, somando todos os navegadores. Costuma ser uma versão nova com "
        "defeito num navegador que não foi testado.\n\nO que olhar: Conta > Operação do servidor, \"Erros no app\" (a "
        "mensagem, a linha do código, a tela e o navegador de cada um).")),
    "host": (200, 15 * 60, "Muitos pedidos com endereço desconhecido", (
        "Chegaram {n} pedidos com um nome de site desconhecido no cabeçalho Host em {janela} (todos recusados). Pode ser "
        "varredura automática ou tentativa de DNS rebinding.\n\nO que olhar: as linhas \"Host desconhecido\" do registro.")),
}


def _janela(segundos):
    return f"{segundos // 3600} hora(s)" if segundos >= 3600 else f"{segundos // 60} minutos"


class Vigia:
    def __init__(self, plataforma):
        self.p = plataforma
        self.contagens = {tipo: plataforma.limitador(f"vigia:{tipo}", regra[0], regra[1]) for tipo, regra in REGRAS.items()}
        self.avisos = plataforma.limitador("vigia:aviso", 1, AVISO_A_CADA_S)

    def notar(self, tipo):
        """Conta um acontecimento. Passando do normal, avisa (uma vez a cada 6 horas por tipo)."""
        regra = REGRAS.get(tipo)
        if not regra:
            return
        agora = self.p.agora()
        contagem = self.contagens[tipo]
        contagem.registrar("todos", agora)
        if not contagem.esgotado("todos", agora) or self.avisos.esgotado(tipo, agora):
            return
        self.avisos.registrar(tipo, agora)
        try:
            self.p.operacao.anotar_aviso(tipo)          # para o painel de operação
        except Exception:
            log.exception("Vigia: não deu para anotar o aviso")
        maximo, janela, assunto, texto = regra
        corpo = texto.format(n=maximo if maximo > 1 else 1, janela=_janela(janela))
        log.warning("Vigia: %s (%s)", assunto, tipo)
        para = self.p.cfg.email_seguranca
        if not para:
            return
        mensagem = (f"Aviso automático do servidor do MeterWatt ({self.p.cfg.url_publica}).\n\n{corpo}\n\n"
                    "Próximo aviso deste tipo: daqui a 6 horas, no mínimo.\n")
        self.p.enviar_email(para, f"[MeterWatt] {assunto}", mensagem)      # pela fila: não segura o pedido

    def conferir_banco(self):
        """Uma vez por dia (__main__.py): integridade, tamanho e idade da cópia de segurança. Devolve o que achou."""
        import os
        from . import copia
        cfg = self.p.cfg
        conn = self.p.db()
        resultado = conn.execute("PRAGMA quick_check").fetchone()[0]
        tamanho = sum(os.path.getsize(cfg.arquivo_banco + fim) for fim in ("", "-wal") if os.path.exists(cfg.arquivo_banco + fim))
        idade = None
        if cfg.backup_automatico:
            copias = copia.listar(cfg)
            idade = (self.p.agora() - os.path.getmtime(copias[-1])) / 3600 if copias else None
        achados = {"integro": resultado == "ok", "tamanho_mb": round(tamanho / 1e6, 1),
                   "copia_horas": None if idade is None else round(idade, 1)}
        limite = max(36, cfg.backup_horas * 3)
        log.info("Banco: %s", achados)
        if resultado != "ok":
            log.error("Banco: quick_check falhou: %s", str(resultado)[:300])
            self.notar("banco_com_defeito")
        if tamanho > cfg.banco_alerta_mb * 1e6:
            self.notar("banco_grande")
        if cfg.backup_automatico and (idade is None or idade > limite):
            self.notar("backup_atrasado")
        if cfg.backup_s3_bucket:
            from . import remoto
            envio = remoto.estado(cfg).get("ultimo_envio")
            achados["copia_externa_horas"] = None if not envio else round((self.p.agora() - envio) / 3600, 1)
            if not envio or self.p.agora() - envio > limite * 3600:
                self.notar("backup_remoto_falhou")
        try:                       # por último: com o banco com defeito, gravar pode falhar, e os avisos já saíram
            self.p.operacao.guardar("conferencia_banco", achados)
        except Exception:
            log.exception("Banco: não deu para guardar a conferência para o painel de operação")
        return achados

    def esperar_envios(self, tempo=5):
        """Para os testes: espera os e-mails saírem."""
        self.p.esperar_emails(tempo)
