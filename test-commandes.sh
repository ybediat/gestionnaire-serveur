#!/usr/bin/env bash
# Test en LECTURE SEULE des commandes du Dépannage et de l'Audit sur un vrai serveur.
# Généré depuis diagnostics.py et regles_audit.py. Ne modifie rien.
# Usage : sudo -v ; bash test-commandes.sh [conteneur] [domaine] 2>&1 | tee resultat.txt
CONTENEUR="${1:-$(docker ps -q 2>/dev/null | head -n1)}"
CONTENEUR="${CONTENEUR:-aucun_conteneur}"
DOMAINE="${2:-example.com}"
export CONTENEUR DOMAINE
sudo -v || echo "(sudo indisponible : les commandes sudo échoueront)"
t() {
  echo "=== [$1] $2"
  printf '$ %s\n' "$3"
  timeout --foreground 30 bash -c "$3"
  echo "--- code $?"
  echo
}

t depannage conteneur_etat "$(cat <<'FIN_CMD'
docker ps -a --filter name=^$CONTENEUR$ --format '{{.Names}}|{{.State}}|{{.Status}}'
FIN_CMD
)"
t depannage conteneur_redemarrages "$(cat <<'FIN_CMD'
docker inspect --format '{{.RestartCount}}' $CONTENEUR
FIN_CMD
)"
t depannage conteneur_sortie "$(cat <<'FIN_CMD'
docker inspect --format '{{.State.ExitCode}}|{{.State.OOMKilled}}|{{.State.Error}}' $CONTENEUR
FIN_CMD
)"
t depannage conteneur_logs "$(cat <<'FIN_CMD'
docker logs --tail 50 $CONTENEUR
FIN_CMD
)"
t depannage conteneur_ports "$(cat <<'FIN_CMD'
docker port $CONTENEUR
FIN_CMD
)"
t depannage conteneur_sante "$(cat <<'FIN_CMD'
docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}sans healthcheck{{end}}' $CONTENEUR
FIN_CMD
)"
t depannage disque "$(cat <<'FIN_CMD'
df -h -x tmpfs -x devtmpfs -x overlay -x efivarfs --output=target,size,used,avail,pcent
FIN_CMD
)"
t depannage inodes "$(cat <<'FIN_CMD'
df -x tmpfs -x devtmpfs -x overlay -x efivarfs --output=target,itotal,iused,iavail,ipcent
FIN_CMD
)"
t depannage memoire "$(cat <<'FIN_CMD'
free -m
FIN_CMD
)"
t depannage charge "$(cat <<'FIN_CMD'
uptime
FIN_CMD
)"
t depannage oom "$(cat <<'FIN_CMD'
sudo dmesg -T
FIN_CMD
)"
t depannage heure "$(cat <<'FIN_CMD'
timedatectl
FIN_CMD
)"
t depannage docker_actif "$(cat <<'FIN_CMD'
systemctl is-active docker
FIN_CMD
)"
t depannage logs_docker_espace "$(cat <<'FIN_CMD'
sudo sh -c 'du -sh /var/lib/docker/containers/*/*-json.log' | sort -rh | head -n 20
FIN_CMD
)"
t depannage images_orphelines "$(cat <<'FIN_CMD'
docker image ls -f dangling=true --format '{{.ID}} {{.Size}}'
FIN_CMD
)"
t depannage journal_ssh "$(cat <<'FIN_CMD'
sudo journalctl -u ssh -n 50 --no-pager
FIN_CMD
)"
t depannage journal_docker "$(cat <<'FIN_CMD'
sudo journalctl -u docker -n 50 --no-pager
FIN_CMD
)"
t depannage fail2ban "$(cat <<'FIN_CMD'
sudo fail2ban-client status sshd
FIN_CMD
)"
t depannage ports_ecoute "$(cat <<'FIN_CMD'
sudo ss -lntp
FIN_CMD
)"
t depannage dns "$(cat <<'FIN_CMD'
getent hosts $DOMAINE
FIN_CMD
)"
t depannage certificat "$(cat <<'FIN_CMD'
echo | openssl s_client -connect $DOMAINE:443 -servername $DOMAINE | openssl x509 -noout -enddate
FIN_CMD
)"
t depannage ufw "$(cat <<'FIN_CMD'
sudo ufw status numbered
FIN_CMD
)"
t audit restart_policy "$(cat <<'FIN_CMD'
docker inspect --format '{{.Name}} {{.HostConfig.RestartPolicy.Name}}' $(docker ps -aq)
FIN_CMD
)"
t audit docker_enabled "$(cat <<'FIN_CMD'
systemctl is-enabled docker
FIN_CMD
)"
t audit stacks_au_boot "$(cat <<'FIN_CMD'
docker compose ls --format json
FIN_CMD
)"
t audit stacks_au_boot#2 "$(cat <<'FIN_CMD'
find /opt/stacks -maxdepth 2 -name 'compose.y*ml'
FIN_CMD
)"
t audit log_rotation "$(cat <<'FIN_CMD'
if test -f /etc/docker/daemon.json; then cat /etc/docker/daemon.json; else echo '@@ABSENT'; fi
FIN_CMD
)"
t audit logs_volumineux "$(cat <<'FIN_CMD'
sudo sh -c 'du -sh /var/lib/docker/containers/*/*-json.log' | sort -rh | head -n 20
FIN_CMD
)"
t audit croissance_disque "$(cat <<'FIN_CMD'
df -h -x tmpfs -x devtmpfs -x overlay -x efivarfs --output=target,size,used,avail,pcent
FIN_CMD
)"
t audit taille_des_services "$(cat <<'FIN_CMD'
sudo du -b --max-depth=1 /opt/stacks
FIN_CMD
)"
t audit journal_systemd "$(cat <<'FIN_CMD'
sudo journalctl --disk-usage
FIN_CMD
)"
t audit journal_systemd#2 "$(cat <<'FIN_CMD'
cat /etc/systemd/journald.conf /etc/systemd/journald.conf.d/*.conf
FIN_CMD
)"
t audit certificats "$(cat <<'FIN_CMD'
echo | openssl s_client -connect example.com:443 -servername example.com | openssl x509 -noout -enddate
FIN_CMD
)"
t audit accessibilite_services "$(cat <<'FIN_CMD'
curl -s -o /dev/null --max-time 10 -w 'HTTP %{http_code} TEMPS %{time_total}' https://example.com; echo " EXIT $?"
FIN_CMD
)"
t audit ports_exposes "$(cat <<'FIN_CMD'
docker ps --format '{{.Ports}}'
FIN_CMD
)"
t audit ports_exposes#2 "$(cat <<'FIN_CMD'
sudo ufw status numbered
FIN_CMD
)"
t audit ssh_durci "$(cat <<'FIN_CMD'
sudo sh -c 'for f in /etc/ssh/sshd_config /etc/ssh/sshd_config.d/*.conf; do test -f "$f" && grep -E -h -i '"'"'^[[:space:]]*(PermitRootLogin|PasswordAuthentication|Port)[[:space:]]'"'"' "$f"; done; true'
FIN_CMD
)"
t audit porte_de_secours "$(cat <<'FIN_CMD'
cat "$HOME/.ssh/authorized_keys"
FIN_CMD
)"
t audit porte_de_secours#2 "$(cat <<'FIN_CMD'
sudo sh -c 'for f in /etc/ssh/sshd_config /etc/ssh/sshd_config.d/*.conf; do test -f "$f" && grep -E -h -i '"'"'^[[:space:]]*(PermitRootLogin|PasswordAuthentication|Port)[[:space:]]'"'"' "$f"; done; true'
FIN_CMD
)"
t audit sauvegardes_recentes "$(cat <<'FIN_CMD'
find /srv/backups -maxdepth 2 -type f -printf '%T@|%s|%p\n'
FIN_CMD
)"
t audit couverture_sauvegardes "$(cat <<'FIN_CMD'
docker ps -a --format '{{.Names}}'
FIN_CMD
)"
