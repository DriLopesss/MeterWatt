# Firmware antigo (ACS712): não use com o PZEM

A pasta `mwatt` é o firmware do primeiro protótipo, com o sensor de corrente ACS712.
Ele só mede corrente, estima a potência com uma tensão fixa e **não tem** a rede
`MeterWatt-XXXX`, a página de configuração, o pareamento com o app nem o PZEM.

Para o PZEM-004T, grave **`firmware/mwatt_pzem/mwatt_pzem.ino`**, com o `config.h`
gerado por `python tools/bancada.py` (veja `docs/teste-do-zero.md`).
