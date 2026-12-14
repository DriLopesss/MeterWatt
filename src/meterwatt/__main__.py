"""Inicia o MeterWatt (aplicativo com contas).

    cd src
    python -m meterwatt                    # desenvolvimento, em http://localhost:8000
    python -m meterwatt --sem-mqtt         # só o site, sem ouvir os medidores
    python -m meterwatt --gerar-chave      # gera a MW_CHAVE_CRIPTO para produção
    python -m meterwatt --gerar-vapid      # gera a MW_VAPID_CHAVE_PRIVADA (notificações no celular)
    python -m meterwatt --backup           # tira uma cópia de segurança agora e sai
    python -m meterwatt --restaurar ARQ    # abre uma cópia num arquivo novo (não mexe no banco em uso)
    python -m meterwatt --lista-espera     # mostra a lista de espera confirmada, em CSV
"""
import argparse
import csv
import logging
import sys
import threading
import time

from . import VERSAO, config, copia, pulso, remoto


def _enviar_para_fora(plataforma, arquivo, log):
    if not plataforma.cfg.backup_s3_bucket:
        return
    try:
        log.info("Cópia enviada para fora: %s", remoto.enviar(plataforma.cfg, arquivo))
    except remoto.ErroRemoto as erro:
        log.error("A cópia NÃO foi para fora: %s", erro)
        plataforma.vigia.notar("backup_remoto_falhou")


def _tarefas(plataforma, parar):
    """A cada 5 minutos: avisos e o pulso para o serviço de fora (MW_PULSO_URL). A cada 15: limpeza de retenção. Uma vez
    por dia: cópia de segurança e conferência do banco (integridade, tamanho e idade da cópia, com aviso pelo vigia)."""
    log = logging.getLogger("meterwatt.tarefas")
    volta = 0
    while not parar.wait(5 * 60):
        volta += 1
        try:
            novos = plataforma.alertas.verificar()
            if novos:
                log.info("Avisos novos: %s", novos)
            if volta % 3 == 0:
                apagados = plataforma.privacidade.reter()
                if any(apagados.values()):
                    log.info("Retenção: %s", {k: v for k, v in apagados.items() if v})
            if volta % 288 == 1:                  # uma vez por dia (e logo depois de ligar)
                falta = plataforma.tarifas.bandeira_pendente()
                if falta:
                    log.warning(falta)
            if plataforma.cfg.backup_automatico and copia.precisa(plataforma.cfg, horas=plataforma.cfg.backup_horas):
                arquivo = copia.fazer(plataforma.cfg)
                log.info("Cópia de segurança gravada em %s", arquivo)
                _enviar_para_fora(plataforma, arquivo, log)
            if plataforma.cfg.backup_s3_bucket and remoto.precisa_conferir(plataforma.cfg):
                try:                              # teste de restauração semanal, da cópia que está lá fora
                    log.info("Cópia externa conferida: %s", remoto.conferir(plataforma.cfg))
                except remoto.ErroRemoto as erro:
                    log.error("Cópia externa NÃO conferiu: %s", erro)
                    plataforma.vigia.notar("backup_remoto_falhou")
            if volta % 288 == 1:                  # depois da cópia, para a primeira não contar como atrasada
                plataforma.vigia.conferir_banco()
            rodada_ok = True
        except Exception:
            log.exception("Falha nas tarefas periódicas")
            rodada_ok = False
        try:
            pulso.enviar(plataforma, rodada_ok)   # só com tudo bem: se parar de chegar, o serviço de fora avisa
        except Exception:
            log.exception("Falha no pulso")
        finally:
            plataforma.fechar_conexao_da_thread()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="meterwatt", description=f"MeterWatt {VERSAO}")
    ap.add_argument("--gerar-chave", action="store_true", help="mostra uma chave nova para MW_CHAVE_CRIPTO e sai")
    ap.add_argument("--gerar-vapid", action="store_true", help="mostra uma chave nova para MW_VAPID_CHAVE_PRIVADA e sai")
    ap.add_argument("--sem-mqtt", action="store_true", help="não conecta ao broker MQTT")
    ap.add_argument("--backup", action="store_true", help="tira uma cópia de segurança cifrada e sai")
    ap.add_argument("--restaurar", metavar="ARQUIVO", help="decifra uma cópia de segurança num arquivo novo e sai")
    ap.add_argument("--backups-externos", action="store_true", help="lista as cópias no armazenamento externo (S3) e sai")
    ap.add_argument("--restaurar-externo", metavar="NOME",
                    help="baixa uma cópia do armazenamento externo, decifra num arquivo novo e sai ('ultimo' = a mais nova)")
    ap.add_argument("--conferir-externo", action="store_true",
                    help="teste de restauração: baixa a cópia externa mais nova, decifra e confere o banco, e sai")
    ap.add_argument("--lista-espera", action="store_true", help="imprime a lista de espera confirmada (CSV) e sai")
    ap.add_argument("--bandeira", nargs=2, metavar=("MES", "COR"),
                    help="registra a bandeira tarifária do mês que a ANEEL anunciou (ex.: 2026-12 amarela; "
                         "cores: verde, amarela, vermelha1, vermelha2) e sai")
    ap.add_argument("--bandeiras", action="store_true", help="mostra as bandeiras registradas e sai")
    ap.add_argument("--fabricar", nargs="+", metavar="ID",
                    help="cadastra medidores fabricados (ids mw-...) e mostra a CHAVE_FABRICA de cada um para o config.h, e sai")
    ap.add_argument("--lote", help="com --fabricar: nome do lote (ex.: 2027-01)")
    ap.add_argument("--refazer", action="store_true", help="com --fabricar: gera outra chave para um id já cadastrado")
    ap.add_argument("--medidores-fabrica", action="store_true", help="lista os medidores cadastrados na fábrica e sai")
    ap.add_argument("--publicar-firmware", nargs=2, metavar=("BINARIO", "MANIFESTO"),
                    help="publica uma versão assinada do firmware (tools/assinar_firmware.py) e sai")
    ap.add_argument("--percentual", type=int, default=10, help="com --publicar-firmware: para quantos %% dos medidores (padrão 10)")
    ap.add_argument("--percentual-firmware", nargs=2, metavar=("VERSAO", "PERCENTUAL"), help="muda o percentual de uma versão e sai")
    ap.add_argument("--retirar-firmware", metavar="VERSAO", help="para de oferecer uma versão (os que já instalaram ficam nela) e sai")
    ap.add_argument("--firmwares", action="store_true", help="lista as versões publicadas e sai")
    ap.add_argument("--admin", metavar="EMAIL", help="dá a uma conta o painel de operação (só abre entrando com chave de acesso) e sai")
    ap.add_argument("--tirar-admin", metavar="EMAIL", help="tira o painel de operação de uma conta e sai")
    ap.add_argument("--admins", action="store_true", help="lista as contas com o painel de operação e sai")
    args = ap.parse_args(argv)
    if args.gerar_chave:
        print(config.gerar_chave())
        return 0
    if args.gerar_vapid:
        from .notificacoes import Vapid
        chave = config.gerar_chave_vapid()
        print(f"MW_VAPID_CHAVE_PRIVADA={chave}")
        print(f"# chave pública (o app pega sozinho em /api/notificacoes): {Vapid(chave, '', lambda: 0).chave_publica}")
        print("# Guarde fora do repositório. Trocar esta chave desliga as notificações de todos os aparelhos.")
        return 0

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = config.carregar()
    except config.ConfiguracaoInvalida as erro:
        print(f"Configuração inválida: {erro}", file=sys.stderr)
        return 2

    if args.restaurar:
        try:
            r = copia.restaurar(cfg, args.restaurar, cfg.arquivo_banco + ".restaurado")
        except (OSError, ValueError) as erro:
            print(f"Não deu para restaurar: {erro}", file=sys.stderr)
            return 1
        print(f"Cópia aberta em {r['arquivo']} ({r['contas']} conta(s)). Para usar: pare o servidor, guarde o banco atual "
              f"com outro nome e renomeie esse arquivo para {cfg.arquivo_banco}.")
        return 0

    if args.backups_externos or args.restaurar_externo or args.conferir_externo:
        try:
            if args.backups_externos:
                for nome in remoto.listar(cfg):
                    print(nome)
            elif args.conferir_externo:
                r = remoto.conferir(cfg)
                print(f"Cópia externa {r['arquivo']} abriu com a chave e o banco está inteiro ({r['contas']} conta(s)).")
            else:
                nome = args.restaurar_externo
                if nome == "ultimo":
                    nomes = remoto.listar(cfg)
                    if not nomes:
                        raise remoto.ErroRemoto("nenhuma cópia no armazenamento externo")
                    nome = nomes[-1]
                destino = cfg.arquivo_banco + ".restaurado-" + time.strftime("%Y%m%d-%H%M%S")
                r = remoto.baixar_e_restaurar(cfg, nome, destino)
                print(f"Cópia {nome} aberta em {r['arquivo']} ({r['contas']} conta(s)). Para usar: pare o servidor, guarde o "
                      f"banco atual com outro nome e renomeie esse arquivo para {cfg.arquivo_banco}.")
        except (remoto.ErroRemoto, ValueError) as erro:
            print(f"Cópia externa: {erro}", file=sys.stderr)
            return 1
        return 0

    from .plataforma import Plataforma
    plataforma = Plataforma(cfg)
    if args.backup:
        arquivo = copia.fazer(cfg)
        print(f"Cópia de segurança gravada em {arquivo}")
        if cfg.backup_s3_bucket:
            try:
                print(f"Enviada para fora: {remoto.enviar(cfg, arquivo)}")
            except remoto.ErroRemoto as erro:
                print(f"A cópia NÃO foi para fora: {erro}", file=sys.stderr)
                return 1
        return 0
    if args.bandeira:
        try:
            b = plataforma.tarifas.registrar_bandeira(*args.bandeira)
        except ValueError as erro:
            print(erro, file=sys.stderr)
            return 2
        valor = f"{b['reais_por_100_kwh']:.3f}".replace(".", ",")
        print(f"Bandeira de {b['mes']}: {b['nome']} (R$ {valor} a cada 100 kWh, sem impostos).")
        return 0
    if args.bandeiras:
        for b in plataforma.tarifas.bandeiras():
            print(f"{b['mes']}  {b['cor']}")
        return 0
    if args.fabricar:
        try:
            feitos = plataforma.medidores.fabricar(args.fabricar, args.lote, args.refazer)
        except ValueError as erro:
            print(erro, file=sys.stderr)
            return 2
        print("# Guarde cada linha só até gravar o medidor: a chave não fica no servidor (só o HMAC dela).")
        for mid, chave in feitos:
            print(f'{mid}  #define CHAVE_FABRICA "{chave}"')
        if not cfg.pareamento_fabrica:
            print("# Atenção: MW_PAREAMENTO_FABRICA está desligado; ids cadastrados exigem a chave, os outros não.")
        return 0
    if args.publicar_firmware or args.percentual_firmware or args.retirar_firmware or args.firmwares:
        try:
            if args.publicar_firmware:
                versao = plataforma.firmware.publicar(*args.publicar_firmware, percentual=args.percentual)
                print(f"Versão {versao} publicada para {args.percentual}% dos medidores. Eles perguntam a cada 6 horas.")
            elif args.percentual_firmware:
                plataforma.firmware.mudar_percentual(args.percentual_firmware[0], args.percentual_firmware[1])
                print(f"Versão {args.percentual_firmware[0]}: agora para {args.percentual_firmware[1]}% dos medidores.")
            elif args.retirar_firmware:
                plataforma.firmware.retirar(args.retirar_firmware)
                print(f"Versão {args.retirar_firmware} retirada: não é mais oferecida.")
            else:
                for f in plataforma.firmware.listar():
                    print(f"{f['versao']}  {f['tamanho']} bytes  {f['percentual']}%  publicada {f['publicado_em']}  "
                          f"{'RETIRADA' if f['retirado'] else 'ativa'}  {f['medidores_com_ela']} medidor(es) nela")
        except (ValueError, OSError) as erro:
            print(erro, file=sys.stderr)
            return 2
        return 0
    if args.admin or args.tirar_admin or args.admins:
        if args.admins:
            for a in plataforma.operacao.administradores():
                print(f"{a['email']}  {a['passkeys']} chave(s) de acesso" + ("" if a["passkeys"] else "  (sem chave: o painel não abre)"))
            return 0
        try:
            plataforma.operacao.marcar_admin(args.admin or args.tirar_admin, ligar=bool(args.admin))
        except ValueError as erro:
            print(erro, file=sys.stderr)
            return 2
        print("Pronto. O painel fica em Conta > Operação do servidor e só abre entrando com chave de acesso."
              if args.admin else "Pronto. A conta não vê mais o painel de operação.")
        return 0
    if args.medidores_fabrica:
        for m in plataforma.medidores.lista_de_fabrica():
            print(f"{m['id']}  lote {m['lote'] or '-'}  cadastrado {m['registrado_em']}  {'pareado' if m['pareado'] else 'livre'}")
        return 0
    if args.lista_espera:
        linhas = plataforma.espera.exportar_confirmados()
        escritor = csv.DictWriter(sys.stdout, fieldnames=["posicao", "email", "indicados", "origem", "confirmado_em"])
        escritor.writeheader()
        escritor.writerows(linhas)
        return 0

    from .web import criar_app
    plataforma.privacidade.reter()
    if not args.sem_mqtt:
        from . import mqtt
        mqtt.iniciar(plataforma)
    parar = threading.Event()
    threading.Thread(target=_tarefas, args=(plataforma, parar), daemon=True, name="tarefas").start()

    app = criar_app(plataforma)
    print(f"MeterWatt {VERSAO} ({cfg.modo}) em {cfg.url_publica}")
    if cfg.email_modo == "arquivo":
        print(f"E-mails de teste vão para {cfg.pasta_instancia}/caixa-de-saida (nada sai do computador).")
    if cfg.pagamento_provedor == "simulado":
        print("Pagamento em modo de teste: nenhuma cobrança é feita de verdade.")
    if not cfg.vapid_chave_privada:
        print("Notificações no celular desligadas: defina MW_VAPID_CHAVE_PRIVADA (gere com --gerar-vapid).")
    if cfg.producao and not (cfg.controlador and cfg.email_privacidade):
        print("Faltam MW_CONTROLADOR e MW_EMAIL_PRIVACIDADE: eles aparecem na política de privacidade e na página "
              "de exclusão de conta, que a Play Store exige.")
    try:
        if cfg.producao:
            from waitress import serve
            serve(app, host=cfg.http_host, port=cfg.http_porta, threads=8)
        else:
            app.run(host=cfg.http_host, port=cfg.http_porta, threaded=True, use_reloader=False)
    finally:
        plataforma.esperar_emails(10)      # os e-mails ainda na fila saem antes de desligar
    return 0


if __name__ == "__main__":
    sys.exit(main())
