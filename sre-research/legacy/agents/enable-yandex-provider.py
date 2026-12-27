"""Register the new agent with SREGym's existing custom-endpoint policy."""

from pathlib import Path

path = Path("/opt/sregym/sregym/service/provider_endpoints.py")
old = '    if agent in {"stratus", "mini-sre"}:'
new = '    if agent in {"stratus", "mini-sre", "yandex_sre"}:'
text = path.read_text()
if new not in text:
    if text.count(old) != 1:
        raise SystemExit("Unexpected provider resolver source; refusing an ambiguous edit")
    path.write_text(text.replace(old, new))
print("Yandex candidate uses the existing restricted custom-endpoint policy")
