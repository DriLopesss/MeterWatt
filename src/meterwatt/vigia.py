"""Vigia: avisa quem opera o servidor quando algo foge do normal, somando todas as contas.

A dona de cada conta já recebe os avisos dela (navegador novo, códigos errados, chave de acesso copiada). O que
ninguém via era o conjunto: um robô testando senhas vazadas em centenas de contas erra uma ou duas vezes em cada,
e nenhuma conta sozinha chama atenção. Aqui cada acontecimento suspeito é contado (na tabela `tentativas`, como
os limites) e, passando do normal, sai um e-mail para MW_EMAIL_SEGURANCA (sem ele, só o registro do servidor).

- No máximo um e-mail do mesmo tipo a cada 6 horas.
- O e-mail não leva e-mail, nome nem endereço de ninguém: só o que aconteceu, quantas vezes e o que fazer.
- O envio sai numa linha de execução separada: um servidor de e-mail lento não segura o pedido nem o banco.
"""
import logging
import threading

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
        self._envios = []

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
        maximo, janela, assunto, texto = regra
        corpo = texto.format(n=maximo if maximo > 1 else 1, janela=_janela(janela))
        log.warning("Vigia: %s (%s)", assunto, tipo)
        para = self.p.cfg.email_seguranca
        if not para:
            return
        mensagem = (f"Aviso automático do servidor do MeterWatt ({self.p.cfg.url_publica}).\n\n{corpo}\n\n"
                    "Próximo aviso deste tipo: daqui a 6 horas, no mínimo.\n")
        envio = threading.Thread(target=self.p.enviar_email, args=(para, f"[MeterWatt] {assunto}", mensagem), daemon=True)
        envio.start()
        self._envios.append(envio)

    def esperar_envios(self, tempo=5):
        """Para os testes: espera os e-mails saírem."""
        for envio in self._envios:
            envio.join(tempo)
        self._envios = [e for e in self._envios if e.is_alive()]
