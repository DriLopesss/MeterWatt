#!/usr/bin/env bash
# Prepara um servidor Ubuntu (22.04 ou 24.04) ou Debian 12 NOVO para o MeterWatt. Rode como root, uma vez:
#
#   curl -fsSLO https://raw.githubusercontent.com/DriLopesss/MeterWatt/main/infra/preparar_servidor.sh
#   less preparar_servidor.sh            # leia antes de rodar como root
#   bash preparar_servidor.sh --chave-ssh "ssh-ed25519 AAAA... voce@computador"
#
# O que faz (pode rodar de novo: o que já está feito fica como está):
#  1. Atualiza o sistema e liga as atualizações de segurança automáticas (reinicia às 04:30 se precisar).
#  2. Cria o usuário "meterwatt" (sem senha; entra só com a chave SSH que você passar) e instala o Docker oficial.
#  3. Firewall (ufw): só SSH, 80 e 443 (site) e 8883 (medidores). A 1883 fica fechada.
#  4. SSH só por chave (sem senha, root só por chave), poucas tentativas, e o fail2ban bloqueando quem insiste.
#  5. 1 GB de swap se o servidor tiver pouca memória, e limite para o tamanho dos registros do sistema.
#  6. Baixa o MeterWatt em /home/meterwatt/MeterWatt e agenda o reinício mensal do Mosquitto (certificado novo).
#
# O que ele NÃO faz: preencher o .env, gerar as chaves e subir o site. Isso segue em docs/implantacao.md.
#
# Atenção: quem está no grupo "docker" consegue virar administrador da máquina. Por isso o usuário meterwatt só
# entra por chave SSH, e essa chave precisa ficar só com vocês.
set -euo pipefail

USUARIO="meterwatt"
CHAVE_SSH=""
PORTA_SSH="22"
REPOSITORIO="https://github.com/DriLopesss/MeterWatt.git"
MEXER_NO_SSH=1
CLONAR=1
TESTE=0

uso() {
  sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
  cat <<'FIM'
Opções:
  --chave-ssh "ssh-ed25519 ..."   chave pública que entra como meterwatt (ou --chave-ssh-arquivo CAMINHO)
  --usuario NOME                  outro nome de usuário (padrão: meterwatt)
  --porta-ssh N                   se o SSH não está na 22
  --sem-mexer-no-ssh              não muda a configuração do SSH (nem desliga a senha)
  --sem-clonar                    não baixa o repositório
FIM
}

while [ $# -gt 0 ]; do
  case "$1" in
    --chave-ssh) CHAVE_SSH="${2:-}"; shift 2 ;;
    --chave-ssh-arquivo) CHAVE_SSH="$(cat "${2:?caminho}")"; shift 2 ;;
    --usuario) USUARIO="${2:?nome}"; shift 2 ;;
    --porta-ssh) PORTA_SSH="${2:?porta}"; shift 2 ;;
    --sem-mexer-no-ssh) MEXER_NO_SSH=0; shift ;;
    --sem-clonar) CLONAR=0; shift ;;
    --teste) TESTE=1; shift ;;          # só para o teste automático: não reinicia serviços que o teste não tem
    -h|--help) uso; exit 0 ;;
    *) echo "Opção desconhecida: $1" >&2; uso >&2; exit 2 ;;
  esac
done

passo() { printf '\n==> %s\n' "$*"; }
aviso() { printf 'AVISO: %s\n' "$*" >&2; }
falha() { printf 'ERRO: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || falha "Rode como root (sudo bash $0 ...)."
[ -r /etc/os-release ] || falha "Sistema desconhecido."
# shellcheck disable=SC1091
. /etc/os-release
case "${ID}:${VERSION_ID}" in
  ubuntu:22.04|ubuntu:24.04|debian:12) ;;
  *) falha "Feito para Ubuntu 22.04/24.04 ou Debian 12 (este é ${PRETTY_NAME:-desconhecido})." ;;
esac
[[ "$USUARIO" =~ ^[a-z][a-z0-9-]{1,30}$ ]] || falha "Nome de usuário inválido: $USUARIO"
if ! [[ "$PORTA_SSH" =~ ^[0-9]{1,5}$ ]] || [ "$PORTA_SSH" -lt 1 ] || [ "$PORTA_SSH" -gt 65535 ]; then
  falha "Porta SSH inválida."
fi
if [ -n "$CHAVE_SSH" ]; then
  [[ "$CHAVE_SSH" =~ ^(ssh-ed25519|ecdsa-sha2-nistp(256|384|521)|ssh-rsa|sk-ssh-ed25519@openssh.com|sk-ecdsa-sha2-nistp256@openssh.com)\ [A-Za-z0-9+/=]{40,}(\ .*)?$ ]] \
    || falha "A chave SSH não parece uma chave pública (começa com ssh-ed25519 AAAA...)."
fi
export DEBIAN_FRONTEND=noninteractive

passo "1/6 Atualizando o sistema"
apt-get update -q
apt-get upgrade -y -q
apt-get install -y -q ca-certificates curl gnupg git ufw unattended-upgrades fail2ban openssh-server cron

passo "Atualizações de segurança automáticas"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'FIM'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
FIM
cat > /etc/apt/apt.conf.d/52meterwatt-upgrades <<'FIM'
// MeterWatt: só as atualizações de segurança, e reinicia de madrugada quando uma delas pede (os contêineres voltam sozinhos).
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:30";
Unattended-Upgrade::Remove-Unused-Dependencies "true";
FIM

passo "2/6 Usuário $USUARIO e Docker"
if ! id "$USUARIO" >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash "$USUARIO"
  passwd --lock "$USUARIO" >/dev/null
fi
CASA="$(getent passwd "$USUARIO" | cut -d: -f6)"
install -d -m 700 -o "$USUARIO" -g "$USUARIO" "$CASA/.ssh"
CHAVES="$CASA/.ssh/authorized_keys"
touch "$CHAVES"
if [ -n "$CHAVE_SSH" ] && ! grep -qxF "$CHAVE_SSH" "$CHAVES"; then
  printf '%s\n' "$CHAVE_SSH" >> "$CHAVES"
fi
chown "$USUARIO:$USUARIO" "$CHAVES"
chmod 600 "$CHAVES"

if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL "https://download.docker.com/linux/${ID}/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${ID} ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
docker compose version >/dev/null 2>&1 || falha "O Docker está instalado, mas sem o 'docker compose'. Instale o docker-compose-plugin."
getent group docker >/dev/null || groupadd docker
usermod -aG docker "$USUARIO"
# Registros dos contêineres com tamanho limitado (sem isso, crescem até encher o disco).
if [ ! -f /etc/docker/daemon.json ]; then
  install -d /etc/docker
  printf '{\n  "log-driver": "local",\n  "log-opts": {"max-size": "20m", "max-file": "5"}\n}\n' > /etc/docker/daemon.json
  [ "$TESTE" -eq 1 ] || systemctl restart docker
fi

passo "3/6 Firewall"
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow "${PORTA_SSH}/tcp" comment "SSH" >/dev/null
ufw allow 80/tcp comment "site (certificado e redirecionamento)" >/dev/null
ufw allow 443/tcp comment "site" >/dev/null
ufw allow 443/udp comment "site (HTTP/3)" >/dev/null
ufw allow 8883/tcp comment "medidores (MQTT com TLS)" >/dev/null
ufw --force enable >/dev/null
# O Docker publica as portas do docker-compose.yml por fora do ufw: por isso a 1883 NÃO está no compose.
echo "Portas abertas: ${PORTA_SSH} (SSH), 80, 443, 8883. Confira de fora com tools/conferir_servidor.py."

passo "4/6 SSH só por chave e fail2ban"
if [ "$MEXER_NO_SSH" -eq 1 ]; then
  if [ ! -s "$CHAVES" ] && [ ! -s /root/.ssh/authorized_keys ]; then
    aviso "Nenhuma chave SSH cadastrada (nem para $USUARIO nem para root): a senha do SSH continua ligada, senão você"
    aviso "ficaria trancado para fora. Rode de novo com --chave-ssh \"ssh-ed25519 ...\"."
  else
    install -d /etc/ssh/sshd_config.d
    cat > /etc/ssh/sshd_config.d/10-meterwatt.conf <<FIM
# MeterWatt (infra/preparar_servidor.sh): só chave, sem senha.
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
PermitRootLogin prohibit-password
PermitEmptyPasswords no
MaxAuthTries 3
LoginGraceTime 30
X11Forwarding no
FIM
    if [ "$PORTA_SSH" != "22" ]; then echo "Port ${PORTA_SSH}" >> /etc/ssh/sshd_config.d/10-meterwatt.conf; fi
    install -d -m 755 /run/sshd
    if sshd -t; then
      if [ "$TESTE" -eq 0 ]; then systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true; fi
      echo "SSH: senha desligada. ANTES de fechar esta janela, abra outra e confira: ssh ${USUARIO}@ESTE-SERVIDOR"
    else
      rm -f /etc/ssh/sshd_config.d/10-meterwatt.conf
      falha "A configuração nova do SSH não passou na conferência (sshd -t). Nada foi mudado no SSH."
    fi
  fi
fi
cat > /etc/fail2ban/jail.d/meterwatt.local <<FIM
# MeterWatt: bloqueia por 1 hora quem erra o SSH 5 vezes em 10 minutos.
[sshd]
enabled = true
port = ${PORTA_SSH}
backend = systemd
maxretry = 5
findtime = 10m
bantime = 1h
FIM
if [ "$TESTE" -eq 0 ]; then systemctl enable --now fail2ban >/dev/null 2>&1 && systemctl restart fail2ban; fi

passo "5/6 Memória e registros"
MEMORIA_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "$MEMORIA_MB" -lt 2048 ] && ! swapon --show | grep -q . && [ ! -f /swapfile ]; then
  if [ "$TESTE" -eq 0 ]; then
    fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile \
      && echo "/swapfile none swap sw 0 0" >> /etc/fstab && echo "1 GB de swap criado (o servidor tem ${MEMORIA_MB} MB)."
  fi
fi
install -d /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=500M\n' > /etc/systemd/journald.conf.d/10-meterwatt.conf

passo "6/6 MeterWatt"
if [ "$CLONAR" -eq 1 ]; then
  if [ ! -d "$CASA/MeterWatt/.git" ]; then
    # Da pasta do usuário: o git do usuário novo não pode depender da pasta onde o root estava (pode ser fechada).
    ( cd "$CASA" && sudo -u "$USUARIO" -H env -u XDG_CONFIG_HOME git clone -q "$REPOSITORIO" "$CASA/MeterWatt" )
  else
    echo "O repositório já está em $CASA/MeterWatt (não mexi)."
  fi
fi
# O Caddy renova o certificado a cada ~60 dias; o Mosquitto só lê o novo quando reinicia.
TAREFA="0 4 1 * * cd $CASA/MeterWatt/infra && docker compose restart mosquitto >/dev/null 2>&1"
# Usuário novo não tem crontab: "crontab -l" falha, e com pipefail isso pararia o script.
OUTRAS=$(crontab -u "$USUARIO" -l 2>/dev/null | grep -vF "docker compose restart mosquitto" || true)
printf '%s\n%s\n' "$OUTRAS" "$TAREFA" | sed '/^$/d' | crontab -u "$USUARIO" -

passo "Pronto"
cat <<FIM
Próximos passos (docs/implantacao.md, a partir do passo 1, já como ${USUARIO}):
  ssh ${USUARIO}@ESTE-SERVIDOR
  cd MeterWatt/infra && cp .env.exemplo .env && chmod 600 .env
  ... gerar as chaves, preencher o .env e: docker compose up -d --build
Depois, do seu computador: python tools/conferir_servidor.py SEU-DOMINIO --remetente DOMINIO-DO-EMAIL
FIM
