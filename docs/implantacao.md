# Como colocar o MeterWatt na internet

Um servidor só, com três peças: o site (`app`), o servidor de mensagens dos medidores (`mosquitto`) e o HTTPS automático (`caddy`). Tudo sobe com um comando.

> **Estado deste guia:** as peças foram testadas uma a uma (veja o fim da página), mas o conjunto com Docker **ainda não rodou num servidor de verdade**. O primeiro teste é de vocês, de preferência com um domínio de teste e sem clientes.

## O que precisa ter
- Um servidor Linux pequeno (1 vCPU, 1 GB de memória já serve para o piloto), com IP fixo. [ADVOGADO: se ficar fora do Brasil, a política de privacidade precisa dizer onde.]
- Um domínio (ex.: `painel.meterwatt.com.br`) com um registro **A** apontando para o IP do servidor.
- Uma conta de envio de e-mail com SMTP (o provedor do domínio costuma ter; serviços como Brevo, Resend e Amazon SES têm faixa gratuita).
- Portas abertas no firewall do servidor: **80** e **443** (site) e **8883** (medidores). A 1883 fica fechada.
- Saída para a internet na porta 443 (as notificações vão para os serviços do Google, da Apple, da Mozilla e da Microsoft; a lista está em [`app-celular.md`](app-celular.md)).

## Aviso de servidor fora do ar

O vigia avisa por e-mail quando algo foge do normal, mas só com o servidor de pé. Para saber quando ele **cai** (máquina
desligada, sem rede, travada), use um serviço de monitoramento de fora com um monitor do tipo *heartbeat*: ele dá um
endereço só seu e avisa (e-mail, app, Telegram, conforme o serviço) quando os sinais param de chegar.

1. No serviço, crie o monitor com **intervalo de 5 minutos** e uns 10 minutos de tolerância.
2. No `.env`: `MW_PULSO_URL=https://...` (o endereço que o serviço deu; em produção, só `https://`). Reinicie o app.
3. A cada 5 minutos, o servidor confere o banco, a conexão com o broker MQTT e o próprio site; só com tudo bem, chama o
   endereço. Se uma rodada das tarefas falhar, também não chama. O painel de operação mostra o último sinal.

O sinal é um pedido vazio: não leva dado de ninguém. O endereço tem um código secreto e nunca vai para o registro do
servidor (só o nome do site). Teste desligando o app (`docker compose stop app`) e veja o aviso chegar.

## Painel de operação

Uma tela no próprio app (Conta > Operação do servidor) com o estado do servidor: medidores online e sem contato, a versão do firmware em cada um e quantos já estão na mais nova publicada, os avisos do vigia dos últimos 30 dias, a idade da cópia de segurança (local e externa), o resultado da conferência diária do banco e o tamanho dele. Não mostra e-mail, nome nem consumo de ninguém.

```bash
docker compose exec app python -m meterwatt --admin voce@exemplo.com.br     # dá o painel a uma conta
docker compose exec app python -m meterwatt --admins                        # quem tem
docker compose exec app python -m meterwatt --tirar-admin voce@exemplo.com.br
```

O painel só abre numa entrada **com chave de acesso** (passkey) de menos de 12 horas: crie uma em Segurança antes. Quem entra com senha vê o aviso para entrar com a chave; quem não é administrador recebe "não encontrado", como se a tela não existisse. Ligar e desligar fica na auditoria da conta.

## Passo a passo
0. **Prepare o servidor novo** (Ubuntu 22.04/24.04 ou Debian 12), como root, com a SUA chave SSH pública (`cat ~/.ssh/id_ed25519.pub` no seu computador; sem ela, `ssh-keygen -t ed25519`):
   ```bash
   curl -fsSLO https://raw.githubusercontent.com/DriLopesss/MeterWatt/main/infra/preparar_servidor.sh
   less preparar_servidor.sh        # leia antes de rodar como root
   bash preparar_servidor.sh --chave-ssh "ssh-ed25519 AAAA... voce@computador"
   ```
   Ele atualiza o sistema e liga as atualizações de segurança automáticas, cria o usuário `meterwatt` (só entra por chave), instala o Docker oficial, fecha o firewall (só SSH, 80, 443 e 8883), desliga a senha do SSH (só se houver chave cadastrada, para ninguém ficar trancado para fora), liga o fail2ban, cria swap em servidor de 1 GB, limita o tamanho dos registros, baixa o MeterWatt e agenda o reinício mensal do Mosquitto. Pode rodar de novo sem estragar nada. **Antes de fechar a janela do root, abra outra e confira que `ssh meterwatt@SERVIDOR` entra.** Testado a cada mudança numa máquina Ubuntu 24.04 limpa do GitHub.
1. Entre como `meterwatt` e copie o exemplo da configuração:
   ```bash
   cd MeterWatt/infra
   cp .env.exemplo .env && chmod 600 .env
   ```
2. Gere a chave e cole no `.env`, em `MW_CHAVE_CRIPTO`:
   ```bash
   docker compose run --rm --no-deps app python -m meterwatt --gerar-chave
   ```
   **Guarde uma cópia dessa chave fora do servidor** (gerenciador de senhas). Sem ela, os backups não abrem e a verificação em duas etapas de todo mundo para de funcionar.
3. Preencha o resto do `.env`: `DOMINIO`, as senhas do `MQTT_*` e do `MW_MQTT_PROVISAO_*` (invente senhas longas e diferentes), o SMTP e os dados do controlador.
   Para as notificações no celular, gere também a `MW_VAPID_CHAVE_PRIVADA` e guarde junto da outra chave (detalhes em [`app-celular.md`](app-celular.md)):
   ```bash
   docker compose run --rm --no-deps app python -m meterwatt --gerar-vapid
   ```
4. Suba tudo:
   ```bash
   docker compose up -d --build
   docker compose logs -f
   ```
   O Caddy pede o certificado HTTPS sozinho. O Mosquitto espera esse certificado aparecer e só então inicia (pode levar um minuto).
5. Abra `https://SEU-DOMINIO`. Crie a sua conta e ative a verificação em duas etapas.
   **Confira de fora**, do seu computador (não precisa ser o servidor):
   ```bash
   python tools/conferir_servidor.py SEU-DOMINIO --remetente DOMINIO-DO-EMAIL --dkim-seletor SELETOR
   ```
   Ele confere o HTTPS e o certificado, os cabeçalhos de segurança, a recusa de nomes estranhos (DNS rebinding), a 1883 fechada, a 8883 com TLS e recusando quem não tem senha, portas internas abertas por engano e os registros SPF, DMARC e DKIM do e-mail. Termina com "0 falha(s)" quando está tudo certo. Rode de novo depois de cada mudança no servidor.
6. Em cada medidor (firmware 3.6 ou mais novo), na página de configuração: servidor = o domínio, **porta = 8883**, usuário e senha = os de `MW_MQTT_PROVISAO_*`. Depois, o código de pareamento. A partir daí o medidor passa a usar a senha só dele.

## Manutenção
- **Atualizar:** `git pull && docker compose up -d --build`.
- **Certificado dos medidores:** o Caddy renova o certificado a cada ~60 dias; o Mosquitto só pega o novo ao reiniciar. O `preparar_servidor.sh` já agenda isto; sem ele, agende uma vez por mês (`crontab -e`):
  ```
  0 4 1 * * cd /caminho/MeterWatt/infra && docker compose restart mosquitto
  ```
- **Backup:** o aplicativo grava uma cópia cifrada em `/dados/backups` a cada `MW_BACKUP_HORAS` (padrão 24; as `MW_BACKUP_MANTER` mais novas). Isso protege contra erro e banco corrompido, **não** contra perder o servidor.
- **Cópia fora do servidor (obrigatória antes de ter clientes):** crie um bucket num armazenamento compatível com S3 e uma chave de acesso só dele, e preencha `MW_BACKUP_S3_*` no `.env` (o exemplo explica cada linha). A partir daí, cada cópia vai para lá **já cifrada** (o provedor não lê nada), o servidor confere o tamanho do lado de lá e, uma vez por semana, baixa a mais nova, decifra e confere o banco inteiro. Qualquer falha avisa `MW_EMAIL_SEGURANCA`. Comandos:
  ```bash
  docker compose exec app python -m meterwatt --backup              # tira uma cópia agora e envia
  docker compose exec app python -m meterwatt --backups-externos    # lista o que está lá fora
  docker compose exec app python -m meterwatt --conferir-externo    # teste de restauração da mais nova
  docker compose exec app python -m meterwatt --restaurar-externo ultimo   # baixa e abre num arquivo novo
  ```
  Por que não o Litestream (que copia o banco a cada segundo): a versão atual (0.5) não cifra antes de enviar (só oferece a cifra do próprio provedor, que tem a chave), então o consumo de todas as casas ficaria legível para quem administra o armazenamento. Com `MW_BACKUP_HORAS=1`, o máximo que se perde é uma hora.
- **Testar a restauração** (faça uma vez antes de ter clientes, e depois a cada alguns meses):
  ```bash
  docker compose exec app python -m meterwatt --restaurar /dados/backups/NOME.mwbackup
  ```
  Ele abre a cópia num arquivo novo e diz quantas contas encontrou, sem tocar no banco em uso.
- **Lista de espera:** `docker compose exec app python -m meterwatt --lista-espera > fila.csv`.
- **Bandeira tarifária (todo mês):** a ANEEL anuncia a bandeira do mês seguinte no fim de cada mês, em datas que ela publica (a de dezembro de 2026 sai em 27/11; o calendário de 2026 está em [gov.br/aneel](https://www.gov.br/aneel/pt-br/assuntos/noticias/2026/bandeira-tarifaria-aneel-divulga-calendario-de-acionamento-para-2026)). Registre no mesmo dia:
  ```bash
  docker compose exec app python -m meterwatt --bandeira 2026-12 amarela     # verde, amarela, vermelha1 ou vermelha2
  docker compose exec app python -m meterwatt --bandeiras                    # o que já está registrado
  ```
  Sem isso, a previsão da conta não soma a bandeira, e o log do servidor lembra uma vez por dia. Os valores de cada cor (R$ por 100 kWh) estão em `src/meterwatt/tarifas.py`: confira quando a ANEEL mudar.
- **Trocar a senha de provisão:** mude no `.env`, e no broker rode
  `docker compose exec mosquitto mosquitto_ctrl -u $MQTT_USUARIO -P 'SENHA' dynsec setClientPassword pareamento 'NOVA'`.

## Atualizar o firmware dos medidores pela internet (firmware 3.8 ou mais novo)
Os medidores perguntam ao servidor, a cada 6 horas, se há versão nova, e só instalam uma versão **assinada pela equipe**, mais nova que a atual, conferindo tamanho e SHA-256 do arquivo. A chave que assina fica **fora do servidor**: quem invadir o servidor não consegue mandar firmware para os medidores.

1. **Uma vez só:** `python tools/assinar_firmware.py gerar-chave ~/chaves-meterwatt`. Guarde a `firmware-privada.pem` com cópia (pendrive ou gerenciador de senhas), nunca no repositório nem no servidor. A pública vai sozinha para `firmware/mwatt_pzem/chave_firmware.h` (commit dela) e a linha `MW_FIRMWARE_CHAVE_PUBLICA=...` vai no `.env`. Grave essa versão em cada medidor pelo USB: os que não têm a chave não atualizam pela internet.
2. **A cada versão:** aumente `VERSAO_FW` no `.ino`, exporte o binário (Arduino IDE: *Sketch > Export Compiled Binary*) com um `config.h` sem nada de um medidor só (sem `CHAVE_FABRICA`) e com `ATUALIZACAO_BANCADA 0` (o `config.h` da bancada não serve: a assinatura da bancada é outra), assine e publique. O `assinar` recusa um binário que não tenha a versão informada dentro (o medidor baixaria a mesma versão para sempre):
   ```bash
   python tools/assinar_firmware.py assinar mwatt_pzem.ino.bin --versao 3.8.1 --chave ~/chaves-meterwatt/firmware-privada.pem
   docker compose cp mwatt_pzem.ino.bin app:/dados/ && docker compose cp mwatt_pzem.ino.bin.manifesto app:/dados/
   docker compose exec app python -m meterwatt --publicar-firmware /dados/mwatt_pzem.ino.bin /dados/mwatt_pzem.ino.bin.manifesto --percentual 10
   ```
3. Comece com 10% dos medidores. Confira em `--firmwares` quantos já estão na versão nova e se continuam mandando leituras; depois `--percentual-firmware 3.8.1 100`. Deu problema: `--retirar-firmware 3.8.1` (para de oferecer na hora) e publique uma 3.8.2 corrigida, porque **um medidor nunca volta para uma versão menor**.

Antes de instalar medidores nas casas, grave todos com o esquema de partições **Minimal SPIFFS (1.9MB APP with OTA)** (README): no esquema padrão o firmware 3.8 já usa 94% do espaço, e o esquema só muda pelo USB.

Limites honestos: durante o download (um ou dois minutos) o medidor para de medir e de mandar. O núcleo Arduino do ESP32 não tem, por padrão, a volta automática para a versão anterior se a nova não ligar: por isso o envio escalonado e o teste na bancada antes de publicar. Só funciona com o medidor na porta 8883 (servidor na internet) e com a senha própria (pareado).

## Mercado Pago (quando forem testar a cobrança)
1. Crie um aplicativo em mercadopago.com.br/developers e pegue as **credenciais de teste**.
2. Em Webhooks, cadastre `https://SEU-DOMINIO/api/pagamentos/webhook/mercadopago` com o evento de assinaturas (*subscription_preapproval*) e copie a **assinatura secreta**.
3. No `.env`: `MW_PAGAMENTO_PROVEDOR=mercadopago`, `MW_MP_ACCESS_TOKEN=TEST-...`, `MW_MP_WEBHOOK_SEGREDO=...`, `MW_PLANO_PRECO=...`. Reinicie com `docker compose up -d`.
4. Use o botão "simular notificação" do painel do Mercado Pago e confira se o servidor respondeu 200. Se responder 401, a assinatura secreta não confere.

A integração foi escrita pela documentação pública e testada com um Mercado Pago de mentira (`tests/servidor/test_pagamentos.py`). **Ainda não conversou com o Mercado Pago de verdade.** Antes de cobrar alguém: fluxo completo com usuário de teste, nota fiscal e a regra de arrependimento em 7 dias. [ADVOGADO/CONTADOR]

## O que foi testado e o que não foi
| Peça | Situação |
|---|---|
| Aplicativo em modo produção (recusa configuração insegura) | Testes automáticos |
| Senha própria por medidor (plugin dynamic-security) | Testado contra o Mosquitto 2.0.18 de verdade, inclusive com o simulador |
| Firmware 3.3 (segredo, volta para a conta de pareamento, porta 8883) | Compila no GitHub (89% da memória) e passa no ESP32 simulado. **Não testado em placa** |
| Conexão criptografada do medidor (TLS, certificado Let's Encrypt) | **Não testada**: precisa do servidor no ar e de uma placa |
| Backup cifrado e restauração | Testes automáticos |
| Dockerfile, docker-compose, Caddy, script do Mosquitto | Executados juntos no GitHub a cada PR que mexe neles (`tools/ensaio_docker.py`, job "Conjunto Docker"): HTTPS pelo Caddy (autoridade interna, domínio `meterwatt.localhost`), medidor simulado pela 8883 com TLS, e-mail por SMTP com STARTTLS (servidor de mentira), cópia de segurança e reinício. **Não testados com domínio de verdade e Let's Encrypt** |
| Mercado Pago | HTTP de mentira nos testes. **Nunca falou com o serviço real** |
| App instalável (manifesto, service worker, sem internet, versão nova) | Chromium de verdade: instalável sem erros, abre sem internet, troca de versão |
| Notificações | Cifra igual ao exemplo da RFC 8291; no Chromium, a mensagem chega ao service worker e vira notificação. **Nunca entregue por um serviço real** (Google, Apple) nem testada num celular |
