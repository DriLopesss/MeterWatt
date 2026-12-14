# Quantos medidores cabem num servidor

Medido em 14/12/2026 com `tools/teste_carga.py`: o servidor de verdade e o Mosquitto presos a **um núcleo** (como um
servidor de 1 vCPU), num Intel Xeon de 2,1 GHz. Cada medidor tem a própria conta e manda uma leitura do PZEM por
segundo; 10% das pessoas ficam com o painel aberto, pedindo o que o app pede (medidores a cada 2 s, "para onde vai
agora" a cada 5 s).

```bash
python tools/teste_carga.py                              # 50, 100, 200 e 400 medidores
python tools/teste_carga.py --medidores 1000,2500 --segundos 30
```

## Processador e tempo de resposta

| Medidores | Painel aberto | Servidor (% de 1 núcleo) | Broker | Memória do servidor | "Agora" atrasado (95%) | Painel (95%) | Erros |
|---|---|---|---|---|---|---|---|
| 100 | 10 | 5,6% | 0,6% | 67 MB | 0,9 s | 5 ms | 0 |
| 300 | 30 | 15,4% | 1,5% | 69 MB | 1,0 s | 8 ms | 0 |
| 600 | 60 | 26,8% | 2,9% | 70 MB | 1,0 s | 9 ms | 0 |
| 1.000 | 100 | 42,3% | 4,7% | 72 MB | 1,0 s | 12 ms | 0 |
| 1.500 | 150 | 52,9% | 4,6% | 75 MB | 1,0 s | 44 ms | 0 |
| 2.500 | 250 | 78,8% | 8,3% | 77 MB | 1,4 s | 41 ms | 0 |

O custo cresce em linha reta: uns 0,3 a 0,4 ms de processador por leitura. Com 2.500 medidores o núcleo ainda dá
conta (o "agora" mais atrasado ficou em 1,7 s). "Agora atrasado" é a leitura mais nova guardada contra o relógio:
como cada medidor manda a cada segundo, até 1 s é o normal.

## O limite de verdade era a memória da cópia de segurança

A cópia diária lia o banco inteiro para a memória antes de compactar e cifrar. Cada medidor ocupa ~1,5 MB a cada
48 h de leituras detalhadas, então com 200 medidores o banco tem ~375 MB. Medido com um banco desse tamanho:

| | Formato 1 (até 14/12) | Formato 2 (em blocos) |
|---|---|---|
| Fazer a cópia | 706 MB de memória, 15,6 s | **62 MB**, 12,1 s |
| Restaurar (e o teste semanal da cópia externa) | 955 MB, 4,2 s | **90 MB**, 3,8 s |

Num servidor de 1 GB, que também tem o app, o Mosquitto, o Caddy e o sistema, o formato 1 estourava a memória por volta
de 100 a 150 medidores. O formato 2 (`copia.py`) compacta e cifra em blocos de ~4 MB, cada um com o número dele e a marca
de último (bloco faltando, fora de ordem ou arquivo cortado não restaura). A cópia externa (`remoto.py`) também envia e
baixa em partes. As cópias do formato 1 continuam restaurando.

## Cuidado ao ler os números

- **Este computador não é o servidor alugado.** Um vCPU de VPS costuma render menos que um núcleo dedicado (o processador
  físico é dividido com outros clientes). Hipótese, não medida: contar com metade. Mesmo assim, com 500 medidores sobra
  folga larga num servidor de 1 vCPU.
- **Disco:** com 1.000 medidores, o banco passa de 1,5 GB (48 h de leituras detalhadas, mais os resumos), e as cópias
  (`MW_BACKUP_MANTER`, 14 por padrão) somam bem mais. Confira o espaço antes de crescer; o painel de operação e o vigia
  (`MW_BANCO_ALERTA_MB`) mostram o tamanho do banco.
- **Conexões:** aqui, poucas conexões MQTT mandaram as leituras de todos (para o servidor, o custo é processar cada
  mensagem). Num servidor de verdade, cada medidor tem a sua conexão TLS; o Mosquitto aguenta milhares, mas a memória
  dele cresce com elas. Confira no servidor de verdade.
- **Não foi medido:** a página inicial com muita gente ao mesmo tempo (é estática, o Caddy serve), o Detetive de aparelhos
  e os relatórios com meses de dados, e o envio de e-mails em massa (avisos de segunda-feira para todas as contas).
