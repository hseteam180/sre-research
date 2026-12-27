#!/bin/zsh
set -eu
port=18081
socket=studio
if [[ "${1:-}" = preview ]]; then
  port=18082
  socket=preview
fi
base=http://127.0.0.1:$port
check_research_socket() {
  /usr/bin/curl --noproxy '*' -fsS --max-time 4 "$base/healthz" 2>/dev/null | /usr/bin/grep -Fq 'sre-research-studio'
}
if ! check_research_socket; then
  source "${0:A:h}/ssh-target.zsh"
  remote_home=$(/usr/bin/ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -- "$host" 'printf "%s" "$HOME"')
  if [[ ! "$remote_home" =~ '^/[A-Za-z0-9._/-]+$' ]]; then
    print -u2 'Не удалось определить домашнюю директорию на сервере.'
    exit 1
  fi
  /usr/bin/ssh -fNT -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
    -o ExitOnForwardFailure=yes -L "127.0.0.1:$port:$remote_home/.local/share/sre-research/data/$socket.sock" -- "$host"
fi
for attempt in {1..6}; do
  if check_research_socket; then
    /usr/bin/open "$base/#/runs"
    exit 0
  fi
  sleep 1
done
print 'Нет соединения с SRE Research. Проверьте SSH и состояние сервера.'
exit 1
