#!/bin/zsh
# User-initiated password transfer only. No secret in shell arguments, local files or terminal output.
set -euo pipefail
source "${0:A:h}/ssh-target.zsh"
/usr/bin/ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -- "$host" \
  'test -s "$HOME/.local/share/sre-research/secure/admin-password" && /usr/bin/head -c 32 "$HOME/.local/share/sre-research/secure/admin-password"' | /usr/bin/pbcopy
print 'Логин admin. Пароль скопирован в буфер обмена. Вставьте его в поле пароля, после входа очистите буфер.'
