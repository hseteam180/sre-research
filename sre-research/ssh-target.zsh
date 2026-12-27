# Shared by the macOS launchers. Never source SSH configuration as shell code.
host=${SRE_RESEARCH_SSH_TARGET:-}
target_file="$HOME/.config/sre-research/ssh-target"
if [[ -z "$host" && -f "$target_file" ]]; then
  host=$(<"$target_file")
fi
if [[ ! "$host" =~ '^([A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9_][A-Za-z0-9_.-]*$' ]]; then
  print -u2 'Укажите SSH-алиас или user@host в ~/.config/sre-research/ssh-target.'
  return 1
fi
