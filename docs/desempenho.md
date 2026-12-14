# Desempenho em celular barato

Medido com `tools/medir_desempenho.py`: Chromium de verdade, processador **6 vezes mais lento** que o computador do
teste, rede **4G fraca** (150 ms, 1,6 Mbit/s), tela de 360×740 com densidade 2, e o navegador dizendo 8 núcleos e
4 GB (como um celular barato de hoje: muitos núcleos lentos). Três rodadas; vale a mediana.

```bash
python tools/medir_desempenho.py                 # celular barato
python tools/medir_desempenho.py --cpu 1         # o mesmo, sem frear o processador
python tools/medir_desempenho.py --json saida.json
```

## O que pesava

Parado (10 s sem ninguém tocar), o app ocupava **o processador inteiro** e mesmo assim não passava de 19 a 27
quadros por segundo: o aparelho não dava conta e as animações engasgavam. Desligando uma coisa de cada vez:

- os três desenhos animados em tela cheia (o fundo com raios e lâmpadas, as partículas das telas de entrada e a casa em
  3D do painel), desenhados com o dobro de pixels em cada direção, 60 vezes por segundo;
- as linhas do fluxo de energia (`stroke-dashoffset` animado repinta a cada quadro);
- o fundo anotava a posição de cada objeto no HTML a cada quadro (o navegador recalculava estilos 60 vezes por segundo).

O "modo leve" que já existia só ligava com 4 núcleos ou menos, e celular barato costuma ter 8.

## O que mudou

- **O app mede o aparelho.** 1,5 s depois de abrir, conta 60 quadros: com a mediana abaixo de 40 por segundo, liga o
  modo leve e guarda o resultado por 7 dias (num aparelho rápido, também guarda e não mede de novo).
- **No modo leve:** os desenhos usam um pixel por ponto (um quarto do trabalho); o fundo anda a ~20 quadros por
  segundo (30 quando alguém arremessa um objeto) e **para depois de 8 s sem toque**, voltando no primeiro toque,
  rolagem ou tecla; as partículas ficam pela metade e a 30 quadros; a casa em 3D, a 15; as linhas do fluxo andam
  aos saltos (7 por segundo), ainda mostrando o sentido da energia.
- Sempre: o fundo atualiza o HTML 4 vezes por segundo em vez de 60.

Num aparelho rápido nada muda (medido com `--cpu 1`: o modo leve não liga e tudo fica a 60 quadros).

## Resultado (mesmo computador, mesmas condições)

| Parado, celular barato | Antes | Depois |
|---|---|---|
| Página inicial | 96% do processador, 27 quadros/s | 61%, 59 quadros/s |
| Painel ao vivo (demonstração) | 100%, 19 quadros/s | 67%, 58 quadros/s |
| Modo leve ligado | 0 de 3 rodadas | 3 de 3 |

Abrir a página, abrir a demonstração e trocar de aba ficaram iguais, dentro da variação entre rodadas (primeira
pintura ~3,0 s, maior pintura ~4,3 s, demonstração ~2,0–2,4 s, troca de aba 0,3–0,8 s).

## Cuidado ao ler os números

- **Sem GPU.** O Chromium do teste desenha tudo no processador. No celular, a GPU faz parte do trabalho dos canvas e da
  composição, então as porcentagens reais tendem a ser menores. Servem para comparar antes e depois, não como medida
  absoluta da bateria.
- **Sem compressão.** O servidor de teste manda os arquivos inteiros (531 KB); em produção o Caddy comprime (zstd/gzip,
  cerca de 135 KB de código mais até 105 KB de fontes, que já vêm comprimidas). A primeira pintura real numa 4G fraca deve ser bem menor que os ~3 s daqui.
- A variação entre rodadas é de uns 5 pontos. Compare sempre na mesma máquina e com 3 rodadas ou mais.
- O que sobra no modo leve está espalhado (canvas ~15 pontos, animações de CSS ~12; sem nenhum dos dois, ~20%).
  Tirar mais seria tirar a cara do app; quem quiser, desliga a casa em 3D no próprio painel, e "reduzir movimento"
  no celular para tudo.
- `tools/conferir_front.py` confere (F64) que um celular lento liga o modo leve sozinho, baixa a resolução do fundo
  e abre leve na vez seguinte.
