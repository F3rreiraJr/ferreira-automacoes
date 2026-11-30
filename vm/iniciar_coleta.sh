#!/bin/bash
# Inicia a coleta dos últimos N dias do Chatmix em segundo plano (padrão: 15). Rode como root:
#   bash /opt/relatorio-sgp/iniciar_coleta.sh 15
# Acompanhar:  tail -n 5 /var/lib/relatorio-sgp/coleta15/coleta.log
# Se a VM reiniciar no meio, rode o mesmo comando de novo: ele continua de onde parou.
DIAS="${1:-15}"
DIR="${DIR:-/opt/relatorio-sgp}"
ENV_FILE="${ENV_FILE:-/etc/relatorio-sgp.env}"
SAIDA="${COLETA_DIR:-/var/lib/relatorio-sgp/coleta15}"

if [ "$2" = "--interno" ]; then   # roda como usuário agente
  set -a; . "$ENV_FILE"; set +a
  export COLETA_DIR="$SAIDA"
  cd "$DIR" || exit 1
  for i in $(seq 20); do
    python3 coletar_recentes_chatmix.py "$DIAS" && break   # se cair por erro, tenta de novo em 2 min
    sleep 120
  done
  exit 0
fi

[[ "$DIAS" =~ ^[0-9]+$ ]] && [ "$DIAS" -ge 1 ] && [ "$DIAS" -le 60 ] || { echo "Use: bash iniciar_coleta.sh 15   (de 1 a 60 dias)"; exit 1; }
[ "$(id -u)" -eq 0 ] || { echo "Rode como root."; exit 1; }
if pgrep -f "coletar_recentes_chatmix.py" >/dev/null; then echo "A coleta já está rodando. Para ver o andamento: tail -n 5 $SAIDA/coleta.log"; exit 0; fi
install -d -o agente -g agente -m 750 "$SAIDA" || exit 1
runuser -u agente -- setsid nohup bash "$DIR/iniciar_coleta.sh" "$DIAS" --interno >> "$SAIDA/coleta.log" 2>&1 < /dev/null &
sleep 3
echo "Coleta dos últimos $DIAS dias iniciada em segundo plano. Você pode fechar esta tela."
echo "Andamento:  tail -n 5 $SAIDA/coleta.log"
