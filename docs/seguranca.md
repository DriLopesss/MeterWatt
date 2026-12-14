# Segurança do aplicativo MeterWatt

O que está no código (`src/meterwatt`) e o que ainda falta para receber clientes de verdade.

## Contas e senhas
- Senha guardada com **Argon2id** (t=2, 19 MiB, p=1, parâmetros mínimos da OWASP). Hash antigo é refeito sozinho no próximo login.
- Regras: 10 a 128 caracteres, fora de uma lista de senhas comuns, sem o e-mail dentro, pelo menos 5 caracteres diferentes.
- **Ninguém descobre se um e-mail tem conta**: cadastro, "esqueci a senha" e reenvio respondem igual; a entrada gasta o mesmo tempo com ou sem conta. Quem tenta cadastrar um e-mail já usado só gera um aviso para o dono do e-mail.
- E-mail precisa ser confirmado (link de 24 h). Links de e-mail levam o token depois do `#`: o navegador não manda essa parte ao servidor, então ela não aparece em registros de acesso.
- Redefinir senha: link de 30 minutos, uso único; encerra todas as sessões.
- **Senhas vazadas** recusadas no cadastro, na troca e na redefinição (Pwned Passwords, k-anonimato: só os 5 primeiros caracteres do SHA-1 saem, com `Add-Padding`). Se o serviço não responder em 3 s, a senha segue. Ligado em produção (`MW_SENHAS_VAZADAS`).
- **Navegador novo:** um cookie de segurança reconhece cada navegador (no banco, só o HMAC). Entrar por um navegador em que a conta nunca entrou manda um e-mail "foi você?", com o link para trocar a senha (o que encerra todas as sessões). A primeira entrada da conta não avisa. Com duas etapas, o aviso só sai depois do código.

## Chaves de acesso (passkeys)
- Entrar sem senha, com a digital, o rosto ou o PIN do aparelho (WebAuthn, `passkeys.py`). O servidor guarda só a **chave pública**: um vazamento do banco não abre nenhuma conta.
- **À prova de página falsa:** o navegador amarra a chave ao endereço do site e o servidor confere a origem e o hash do `rpId`. Uma página de golpe idêntica não consegue usar a chave (o golpe que derruba senha + código do autenticador não funciona).
- Exige a verificação da pessoa no aparelho (UV), então vale como duas etapas (inclusive com `MW_EXIGIR_2FA`). A sessão guarda como foi aberta (`senha`, `senha+2fa` ou `passkey`).
- Desafio aleatório de 256 bits, uso único, 5 minutos, guardado como hash; o de criar não serve para entrar. Assinaturas ES256, EdDSA e RS256 (2048 bits ou mais). Contador de uso que volta para trás (chave copiada) é recusado e avisa a dona.
- O aparelho guarda um número aleatório por conta, nunca o e-mail. Entrar não pede o e-mail (ninguém descobre se um e-mail tem conta). Pedidos de entrada: 30 a cada 15 minutos por rede.
- Criar ou apagar uma chave pede a senha de novo (e o código, com duas etapas) e avisa por e-mail. Até 10 por conta.
- Testado com um autenticador escrito nos testes (assinatura, origem falsa, chave de outro site, sem verificação, contador, repetição, 120 respostas embaralhadas que nunca viram erro 500) e, no navegador de verdade, com o autenticador virtual do Chromium (`tools/conferir_front.py`, F26 e F27).

## Acessos que duram mais que a sessão
- Criar uma **chave do Home Assistant** e **convidar alguém para ver a casa** pedem a senha de novo (e o código, com duas etapas). Os dois continuam valendo depois de trocar a senha: sem isso, quem roubasse só o cookie da sessão deixava uma porta aberta para depois. A dona recebe e-mail quando uma chave é criada e quando alguém aceita o convite.

## Verificação em duas etapas
- TOTP (RFC 6238, 6 dígitos, 30 s, ±1 passo), testado com os vetores da RFC. Código usado não vale de novo.
- Segredo **cifrado** no banco (Fernet, chave `MW_CHAVE_CRIPTO` fora do banco).
- 10 códigos de backup de uso único, guardados como HMAC. Usar um avisa por e-mail.
- 5 códigos errados derrubam a meia-sessão; ela também expira em 5 minutos.
- No máximo 10 códigos errados por hora **por conta**, valendo mesmo que a pessoa entre de novo com a senha (sem isso, quem tinha a senha repetia "entrar, 4 códigos" sem fim). Ao chegar no limite, a dona da conta recebe um e-mail.
- `MW_EXIGIR_2FA=1` bloqueia painel e medidores para contas sem 2FA. Privacidade continua liberada (direitos do titular).

## Sessões
- Token aleatório de 256 bits num cookie `HttpOnly`, `SameSite=Strict`, `Secure` e com prefixo `__Host-` em produção. No banco fica só o SHA-256 do token.
- Token novo ao concluir a entrada (contra fixação de sessão). Expira com 24 h sem uso e, no máximo, em 14 dias.
- A pessoa vê onde a conta está aberta (tipo de navegador, rede /24 e como entrou: senha, senha e código, ou chave de acesso) e encerra qualquer sessão.
- Trocar senha ou ativar 2FA encerra as outras sessões (e as notificações nos outros aparelhos) e avisa por e-mail.

## Pedidos
- **CSRF**: token por sessão, obrigatório no cabeçalho `X-CSRF-Token` em tudo que altera dados; comparação em tempo constante.
- Pedidos que alteram dados precisam ser JSON e vir da própria origem (`Origin` e `Sec-Fetch-Site`).
- Corpo máximo de 64 KB. Erros sempre em JSON, sem detalhes internos.
- Cabeçalhos: CSP só com `'self'` (sem `unsafe-inline`, sem nada de fora: as fontes são servidas pelo próprio servidor), HSTS, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, COOP, CORP e COEP (`require-corp`), `Origin-Agent-Cluster` e `X-Permitted-Cross-Domain-Policies: none`. Com HTTPS, `upgrade-insecure-requests`.
- **Trusted Types** (`require-trusted-types-for 'script'`): o navegador recusa texto solto em `innerHTML`, `eval`, `src` de `<script>` e afins. Só a política `meterwatt` do `app.js` cria endereço de script, e só `/sw.js` e `/estatico/demonstracao.js`. Um script injetado não consegue carregar outro.
- **Relatórios da CSP** em `/api/csp` (os dois formatos): o servidor registra a diretiva, o que foi bloqueado e a página, sem a parte depois do `?`, no máximo 20 por minuto por rede. `tools/conferir_front.py` falha se aparecer algum (F63).
- `Clear-Site-Data`: sair limpa o cache do navegador; excluir a conta limpa cache e armazenamento.
- Links com token (confirmar e-mail, redefinir senha, lista de espera, convite da casa): 30 a cada 15 minutos por rede.
- **DNS rebinding:** o cabeçalho `Host` só pode ser o nome da `MW_URL_PUBLICA`, `localhost` ou um endereço IP (outros nomes: `MW_HOSTS_PERMITIDOS`, separados por vírgula). Sem isso, um site de fora podia fazer o próprio nome apontar para o servidor da bancada, na rede de casa, e ler as respostas. Os outros recebem 421.
- **Varredura** (`tests/servidor/test_varredura.py`): toda rota da API recebe valores estranhos no caminho, na busca, no corpo e nos cabeçalhos, com e sem sessão, e nenhuma pode responder 500. Ela achou dois erros 500 em 08/12/2026 (corrigidos): um código de duas etapas com "²" ou "١" e o cabeçalho de casa compartilhada com "²".
- Limites de tentativas: login 5 por e-mail e 30 por rede a cada 15 min; formulários públicos 10 por hora por rede; senha pedida de novo em ações sensíveis 5 a cada 15 min; cópia dos dados 5 por hora. Guardados no banco (`limites.py`, tabela `tentativas`, chaves como HMAC): valem depois de reiniciar o servidor e entre processos; uma tentativa errada conta mesmo quando a operação é desfeita. Se o banco estiver ocupado, a contagem cai para a memória.
- `/.well-known/security.txt` (RFC 9116) com o contato de segurança (`MW_EMAIL_SEGURANCA`) e a política em `SECURITY.md`.
- Recurso de outra conta responde **404**, igual a um que não existe.
- No navegador, nada de `innerHTML` com dado do servidor.
- E-mail que vai para um endereço digitado por outra pessoa (convite da casa): assunto fixo, e o nome da conta só com letras, espaços, apóstrofo e hífen (sem isso, o nome virava um e-mail de golpe com o remetente do MeterWatt).

## Vigia (avisos para quem opera o servidor)
- `vigia.py` soma acontecimentos suspeitos de **todas as contas** e manda e-mail para `MW_EMAIL_SEGURANCA` quando passam do normal: 100 senhas erradas em 15 minutos (robô testando senhas vazadas, que erra pouco em cada conta), 3 contas com as duas etapas bloqueadas em 1 hora, 10 assinaturas de chave de acesso erradas em 1 hora, qualquer chave de acesso copiada, 20 pareamentos recusados em 1 hora, 50 bloqueios da CSP ou 200 pedidos com `Host` desconhecido em 15 minutos.
- No máximo um e-mail por tipo a cada 6 horas, sem e-mail, nome ou endereço de ninguém. Sem `MW_EMAIL_SEGURANCA`, só o registro do servidor. O envio não segura o pedido.
- **Pulso** (`pulso.py`, `MW_PULSO_URL`): para saber quando o servidor cai, ele chama a cada 5 minutos o endereço de um serviço de monitoramento de fora, só com banco, MQTT, site e tarefas bem. O endereço (que tem um código secreto) não vai para o registro; o pedido não leva dado de ninguém; em produção, só `https://`.
- **Painel de operação** (`operacao.py`, `GET /api/operacao`): só para contas marcadas pela linha de comando do servidor (`--admin`; não há rota web que dê esse poder) e só numa sessão aberta **com chave de acesso há menos de 12 horas**, então uma senha vazada, mesmo com o código das duas etapas, não abre. Para quem não é administrador, a resposta é idêntica à de uma rota inexistente. Não abre na casa compartilhada, vai com `Cache-Control: no-store` e não traz e-mail, nome nem consumo de ninguém (só contagens e o id de cada medidor). Ligar e desligar fica na auditoria.

## Medidores e MQTT
- Pareamento por código de 8 caracteres (31 símbolos, ~10¹² combinações), 15 minutos, no máximo 3 ativos por conta, guardado como HMAC. 10 códigos errados por aparelho em 15 min bloqueiam aquele aparelho, e 60 por minuto somando todos os aparelhos param os pedidos de todo mundo por um minuto (a conta de provisão pode publicar em nome de qualquer id).
- Medidor que já é de outra conta não é transferido. Um aparelho que já foi visto só é pareado de novo com o mesmo segredo (é ele mesmo), mesmo depois de removido de uma conta (`medidores_conhecidos`).
- Mensagem de aparelho não pareado é descartada (nada é guardado). Mensagens acima de 2 KB, fora do formato ou mais rápidas que 0,8 s são ignoradas.
- Energia: um salto do contador maior que 30 kW durante o intervalo não é somado. Minutos guardados sem conexão: no máximo 120 mensagens a cada 10 minutos por medidor, um minuto a cada 50 s ou mais, só depois da última leitura ao vivo, e nunca baixam o contador.
- **Senha própria por medidor** (`MW_MQTT_DYNSEC=1`, Mosquitto com o plugin dynamic-security): no pareamento, o medidor manda um segredo de 128 bits que ele mesmo sorteou; o servidor cria no broker um usuário só dele, preso ao id de cliente dele, com permissão apenas para `meterwatt/<id>/...`. Antes de parear, o medidor usa uma conta de "provisão" que só consegue pedir pareamento e ler as respostas, que chegam em `meterwatt-resposta/<16 letras sorteadas a cada pedido>` (firmware 3.6). Remover o medidor apaga o usuário. Um código válido de outra conta nunca troca a senha de um medidor que já tem dono. Testado contra o Mosquitto 2.0.18.
- **Conexão criptografada**: firmware 3.3 usa TLS na porta 8883 e confere o certificado do servidor (raiz da Let's Encrypt em `ca_raiz.h`). Não testado em placa.
- **Cadastro de fábrica** (firmware 3.7): `python -m meterwatt --fabricar mw-... --lote X` gera uma chave de 128 bits por medidor, guarda só o HMAC dela e mostra a linha `CHAVE_FABRICA` para o `config.h` daquele aparelho. Um id cadastrado só faz o primeiro pareamento com a chave certa; com `MW_PAREAMENTO_FABRICA=1`, ids sem cadastro são recusados. Fecha a brecha da revisão de 08/12: quem tem a senha de provisão não "reserva" mais um medidor ainda não vendido. Depois do primeiro pareamento vale o segredo do próprio aparelho, como antes.
- **Firmware pela internet assinado** (firmware 3.8, `atualizacao.h`, `firmware.py`, `tools/assinar_firmware.py`): o medidor só instala uma versão maior que a atual cujo manifesto (versão, tamanho, SHA-256) tenha assinatura ECDSA P-256 da chave da equipe, gravada nele; o arquivo baixado tem que bater com o SHA-256 assinado, senão é descartado. A chave privada nunca está no servidor: invadir o servidor não permite mandar firmware. Só medidores pareados baixam (id e senha própria por HTTP Basic, conferidos pelo HMAC do pareamento; 30 erros por hora bloqueiam a rede); o binário nunca fica público. Envio escalonado por percentual e retirada imediata. Testado: assinatura do Python conferida pela OpenSSL do mesmo jeito que a mbedTLS confere no medidor, manifesto mexido recusado, firmware simulado compila e não abre conexão sem chave. **Não testado numa placa de verdade.**
- A senha de provisão está em todo medidor, então conta como pública. Desde o firmware 3.6 ela não lê mais os comandos de ninguém (antes via o id de todos os medidores), e o id de cliente de cada medidor leva um sufixo sorteado que só ele conhece: entrar com o id dele não derruba mais a conexão. Medidores com firmware anterior ao 3.6 não completam o pareamento (não recebem a resposta).
- Revisão de segurança independente em 25/11/2026 (um revisor que não escreveu o código, com testes de prova): 4 falhas, todas corrigidas no PR #21 com testes que as reproduzem. Nenhuma permitia ler dados de outra conta.
- **Segunda revisão independente em 08/12/2026** (chaves de acesso, casa compartilhada, Home Assistant, pedidos, MQTT, webhook), com 12 testes de prova em `tests/servidor/test_revisao_dez.py`. Achou e foi corrigido:
  - **Alta:** com `MW_MQTT_DYNSEC=1`, um pareamento falso com o nome do usuário administrador do broker (ou da provisão) como id de medidor trocava a senha dele e entregava o broker. Agora id de medidor precisa começar com `mw-`, os nomes do servidor e da provisão são recusados, e o servidor nunca manda trocar senha, id ou apagar um usuário que não tenha nome de medidor.
  - **Média:** "esqueci a senha" e "reenviar confirmação" demoravam mais com um e-mail que tem conta (o pedido esperava o SMTP). Os e-mails agora saem por uma fila, fora do pedido.
  - **Baixas:** reenviar o convite da casa escapava do limite diário (agora 10 envios por conta e 3 por destinatário por dia, contados a cada envio); o limite de entrada por chave de acesso zerava a cada entrada; cinco formatos estranhos davam erro 500 (`origin` em lista, `userHandle` e token CSRF fora do ASCII, CBOR com UTF-8 quebrado, webhook com `data` que não é objeto).
  - Das observações: limites "por rede" contam o /64 inteiro no IPv6; o mesmo código de duas etapas (ou de backup) não vale duas vezes nem em pedidos simultâneos; o nome da chave de acesso perde caracteres de controle e de direção do texto; o e-mail de senha redefinida lista o que continua valendo (chaves de acesso, chaves do Home Assistant, quem vê a casa).
  - Ficou como está, de propósito: o desafio de entrada por chave de acesso não é preso ao navegador que pediu (só importaria com um script injetado, que a CSP e os Trusted Types barram); um id de medidor nunca visto podia ser "reservado" na conta de quem tem a senha de provisão. **Resolvido em 14/12/2026** com o cadastro de fábrica (acima), em produção com `MW_PAREAMENTO_FABRICA=1`.
- Sem o dynamic-security (rede de casa), vale o esquema antigo: `infra/mosquitto-acl.exemplo`.

## App instalado e notificações
- O service worker (`/sw.js`) guarda só a casca do app e **nunca** responde `/api/` com algo guardado: os dados da conta sempre vêm do servidor, com a sessão de verdade.
- Notificações cifradas de ponta a ponta (RFC 8291 com aes128gcm, RFC 8188) e pedidos assinados pelo servidor (VAPID, RFC 8292, chave `MW_VAPID_CHAVE_PRIVADA`). A cifra confere byte a byte com o exemplo da RFC.
- **SSRF**: o endereço de entrega vem do navegador. Só são aceitos endereços HTTPS, na porta 443 e sem usuário, dos serviços conhecidos (`fcm.googleapis.com`, `updates.push.services.mozilla.com`, `*.push.apple.com`, `*.notify.windows.com`), e o envio não segue redirecionamentos. Conferido de novo a cada envio.
- Endereço e chaves de cada aparelho cifrados no banco (Fernet); o hmac do endereço evita duplicar. Inscrição que não abre mais (chave de cifra trocada) é descartada.
- Inscrição de outra conta: ao entrar num navegador que estava inscrito por outra pessoa, a inscrição antiga sai (os avisos dela não aparecem no aparelho de quem entrou agora).
- Trocar ou redefinir a senha, ativar o 2FA e encerrar sessões também desligam as notificações nos outros aparelhos.
- Teste de notificação: 5 a cada 15 minutos por conta.

## Vigilância no GitHub
- **Dependências travadas** com hash (`src/requirements-trava.txt`, `pip-compile --generate-hashes`): o Docker só instala o que confere. O **Dependabot** propõe as atualizações (Python, GitHub Actions e o gerador do app Android).
- Job **Segurança** em cada PR e toda segunda-feira: `pip-audit` (falhas conhecidas nas bibliotecas) e `gitleaks` (senhas e chaves no código e nos commits do PR), com o binário conferido pelo SHA-256 publicado.

## Banco
- SQLite com WAL, chaves estrangeiras e `secure_delete` (o que é apagado é sobrescrito). Arquivo com permissão 600.
- Migrações versionadas (`PRAGMA user_version`). O esquema passa para PostgreSQL quando houver muitos clientes.

## Produção
`MW_MODO=producao` se recusa a subir sem chave de criptografia, sem HTTPS na URL pública, com cookie inseguro ou sem SMTP. Use atrás de Caddy ou nginx com HTTPS e `MW_CONFIAR_PROXY=1`. Faça backup do banco **e** da chave (separados).

## Pagamentos
- O número do cartão nunca passa pelo MeterWatt: a pessoa paga na página do Mercado Pago.
- O aviso do Mercado Pago (webhook) só é aceito com a assinatura HMAC-SHA256 do cabeçalho `x-signature`; o conteúdo do aviso serve apenas para saber qual assinatura consultar na API.
- O pagamento simulado é recusado em produção (aprovaria assinaturas sem cobrar).
- Excluir a conta cancela a cobrança antes; se o cancelamento falhar, a conta não é excluída.

## Cópias de segurança
- Diárias, compactadas e cifradas com a `MW_CHAVE_CRIPTO` (arquivo com permissão 600). Restaurar nunca sobrescreve o banco em uso.
- Formato 2 (dez/2026): cifradas em blocos de ~4 MB (Fernet em cada um), com o número do bloco e a marca de último dentro da parte cifrada. Bloco faltando, trocado de lugar, a mais ou arquivo cortado é recusado na restauração, que apaga o que gravou pela metade. Memória constante (veja `docs/capacidade.md`). O formato 1 continua restaurando.
- Levar as cópias para fora do servidor é tarefa de quem opera (veja `docs/implantacao.md`).

## Ainda falta
- [ ] Pentest independente antes do lançamento.
- [x] Limites de tentativa guardados no banco (valem entre processos e depois de reiniciar).
- [x] Verificar senhas vazadas (Have I Been Pwned, consulta k-anonymity).
- [x] Alertas de login em aparelho novo.
- [x] Entrar com passkey (WebAuthn).
- [ ] Firmware assinado e memória cifrada no ESP32 (secure boot e flash encryption: grava fusíveis, sem volta; para a placa de produção).
- [ ] Cópia automática dos backups para fora do servidor e ensaio de restauração.
- [ ] Testar em placa: senha própria, TLS e a volta para a conta de pareamento.
- [ ] Rodar o conjunto Docker num servidor de verdade (no GitHub ele já roda a cada PR: `tools/ensaio_docker.py`).
