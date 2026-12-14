# Testar o MeterWatt do zero, com o PZEM de verdade

Guia para quem recebeu o ESP32 e o PZEM e vai testar num computador com Windows sem nada instalado.
Leva umas 3 horas. **A parte da rede elétrica só com eletricista.**

> O código do PZEM está no ramo principal (`main`). Baixar o ZIP pela página do repositório já traz a versão certa.

## Regras de segurança

- O ESP32 só é alimentado pelo USB do computador.
- A rede elétrica só encosta nos bornes de tensão do PZEM, e quem liga é o eletricista.
- Disjuntor desligado para qualquer ligação. Caixa fechada com a rede ligada.
- O TX do PZEM (5 V) nunca vai direto num pino do ESP32: sempre pelo conversor de nível lógico.

## Ter em mãos

ESP32 DevKit e cabo USB **de dados**; PZEM-004T v3.0 **TTL** com o anel; conversor de nível lógico
BSS138 (4 canais) e fios jumper; multímetro e alicate amperímetro True RMS; uma carga conhecida
(chaleira ou ferro de passar).

## 1. Instalar os programas

- **Git:** https://git-scm.com/download/win
- **Python 3.12 ou mais novo:** https://www.python.org/downloads/ (marque **Add python.exe to PATH**)
- **Mosquitto:** https://mosquitto.org/download/ (instalador do Windows, 64 bits)
- **Arduino IDE 2:** https://www.arduino.cc/en/software
  - Em File → Preferences → *Additional boards manager URLs*: `https://espressif.github.io/arduino-esp32/package_esp32_index.json`
  - Em Boards Manager: **esp32** da Espressif Systems.
  - Em Library Manager: **PubSubClient** (Nick O'Leary) e **WiFiManager** (tzapu).
- **Driver USB do ESP32**, se o Gerenciador de Dispositivos não mostrar uma porta COM ao ligar a placa:
  chip **CP2102** → driver CP210x da Silicon Labs; chip **CH340** → driver CH341SER da WCH.
  Se nada muda no Gerenciador ao ligar a placa, troque o cabo (muitos só carregam).

## 2. Baixar e ligar

```powershell
cd "$HOME\Documents"
git clone https://github.com/DriLopesss/MeterWatt.git
cd MeterWatt
pip install -r src\requirements.txt
python tools\bancada.py
```

O `bancada.py` sorteia as senhas, descobre o IP do computador, gera `firmware\mwatt_pzem\config.h` (não renomeie nem apague o `config.example.h`: é dele que o `config.h` sai)
e liga o Mosquitto e o site. Na primeira vez ele mostra dois comandos para liberar o firewall: rode
num PowerShell **como administrador**. Deixe a janela aberta: ela mostra quando o medidor conecta.

Abra http://localhost:8000, crie uma conta e confirme pelo link que aparece na janela (Ctrl+clique).

## 3. Gravar o ESP32 e parear (sem o PZEM)

1. Na Arduino IDE, abra `firmware\mwatt_pzem\mwatt_pzem.ino` (nunca o da pasta `firmware\legado`, que é do ACS712 e não cria a rede `MeterWatt-XXXX`), escolha **ESP32 Dev Module**, em *Tools > Partition Scheme* **Minimal SPIFFS (1.9MB APP with OTA/190KB SPIFFS)**, a porta COM, e grave.
   Se travar em `Connecting....`, segure o botão **BOOT** da placa.
2. Serial Monitor em **115200**: aparece `MeterWatt v3.8.0` e a rede `MeterWatt-XXXX`.
3. No site: **Medidores → Adicionar medidor**. Deixe o código na tela.
4. No celular, entre na rede `MeterWatt-XXXX` (a senha aparece na janela do `bancada.py`), toque em
   **Configure WiFi**, escolha o Wi-Fi da casa (o mesmo do computador), deixe a **Senha MQTT em branco**
   e digite o **código de pareamento**. Salve.

Esperado: a janela do `bancada.py` mostra `[broker] conectou: mw-...`, o site mostra **pareado!** e o
medidor aparece com "o sensor não deu leitura". Isso é normal sem o PZEM.

## 4. Ligar o PZEM ao ESP32 (mesa, sem rede, USB desligado)

| PZEM | Conversor de nível | ESP32 |
|---|---|---|
| 5V | HV | VIN (ou 5V) |
| GND | GND (dos dois lados) | GND |
| TX | HV1 → LV1 | GPIO16 |
| RX | HV2 → LV2 | GPIO17 |
| | LV | 3V3 |

Religue o USB. Continua `sem_resposta`: **é o esperado**, o PZEM só responde com a rede ligada.

## 5. Com o eletricista: rede ligada

O eletricista liga os bornes de tensão (com disjuntor ou fusível próprio) e passa o anel em volta de
**um fio só**. Depois:

- **Sem carga:** a tensão do app bate com o multímetro (até uns 2%) e a corrente fica perto de 0 A.
- **Com a chaleira:** a corrente bate com o alicate (meta: erro abaixo de 5%), o fator de potência fica
  perto de 1,00 e os watts sobem e descem na hora.
- **Calibração (opcional):** numa janela, `cd src` e `python dashboard.py` (com `MQTT_USUARIO` e
  `MQTT_SENHA` da bancada); noutra, `python tools\calibrar.py anotar` e, no fim, `python tools\calibrar.py relatorio`.

## 6. O que olhar no app

- **Painel:** o número de agora muda a cada segundo, sem o aviso de dados simulados.
- **Medidores:** tensão, corrente, fator de potência, frequência e o osciloscópio com as ondas reais.
- **Sem conexão:** feche o `bancada.py` por uns 5 minutos com a chaleira ligada um pouco, ligue de
  novo e veja os minutos guardados voltarem no gráfico de 24 horas.
- **Celular:** no mesmo Wi-Fi, `http://IP-do-computador:8000`.

## 7. Atualização pela internet (sem fio, sem a rede elétrica)

Testa o firmware 3.8: a placa baixa uma versão nova assinada, confere e troca sozinha. Pode ser feito só com o
ESP32 no USB, sem o PZEM e sem o eletricista. A chave usada aqui é **só de teste** (fica na pasta `bancada\`) e
nunca vale num medidor de produção.

1. Se o `config.h` é de antes deste passo, gere de novo e grave o ESP32: `python tools\bancada.py --refazer-config`
   (o Monitor Serial continua mostrando `MeterWatt v3.8.0`). Pareie como no passo 3.
2. Com a bancada ligada, no `mwatt_pzem.ino` mude `#define VERSAO_FW "3.8.0"` para `"3.8.1"` e exporte o binário
   (Arduino IDE: **Sketch > Export Compiled Binary**; o arquivo `mwatt_pzem.ino.bin` aparece na pasta `build`).
   **Não grave pelo USB.**
3. Noutro terminal, na pasta do repositório:
   ```
   python tools\bancada.py --publicar-teste firmware\mwatt_pzem\build\esp32.esp32.esp32\mwatt_pzem.ino.bin
   python tools\bancada.py --verificar-agora mw-XXXXXXXXXXXX
   ```
   (o id aparece em Medidores; sem o segundo comando, a placa pergunta 2 minutos depois de reiniciar.)
4. Esperado no Monitor Serial: `Atualizacao: baixando a versao 3.8.1`, a placa reinicia sozinha e volta com
   `MeterWatt v3.8.1`, conecta e o site mostra a versão nova no cartão do medidor.
5. Volte `VERSAO_FW` para `"3.8.0"` no `.ino` (não deixe a versão de teste no Git).

Se aparecer `A ASSINATURA NAO CONFERE`, o firmware da placa é de outro computador (outra chave de teste): grave
de novo pelo USB com o `config.h` daqui. `O servidor respondeu 401`: a placa não está pareada nesta bancada.

## Se algo der errado

| O que aparece | O que fazer |
|---|---|
| A rede `MeterWatt-XXXX` não aparece | Firmware errado gravado (confira `MeterWatt v3.8.0` no Serial Monitor) ou Wi-Fi antigo salvo na placa: aperte o BOOT rapidinho; se não abrir, segure 6 s |
| Nenhuma porta COM | Troque o cabo; instale o driver CP210x ou CH340 |
| `[broker] RECUSOU` | A senha MQTT do medidor não é a desta máquina (gravado em outro computador?): grave o ESP32 de novo com o `config.h` daqui |
| "A porta 1883 já está em uso" | Mosquitto antigo aberto: `Get-Process mosquitto -ErrorAction SilentlyContinue \| Stop-Process -Force` (ou `net stop mosquitto` como administrador) |
| "O config.h aponta para outro IP" | O IP do computador mudou: `python tools\bancada.py --refazer-config` e grave o ESP32 de novo |
| `git checkout` mostra `D ...config.example.h` | O exemplo foi renomeado: `git restore firmware/mwatt_pzem/config.example.h` e `python tools\bancada.py --refazer-config` |
| `MQTT: falhou (estado -2)` | Firewall, IP errado ou Wi-Fi do PC como rede pública |
| `sem_resposta` com a rede ligada | Confira 5V, GND, TX → GPIO16, RX → GPIO17 pelo conversor |
| `crc_invalido` | Fios mais curtos, GND comum |

Mande para a Dri: o passo em que parou, as últimas 20 linhas do Serial Monitor e um print da janela do
`bancada.py`. **Não mande o `config.h` nem a pasta `bancada\`** (têm as senhas).
