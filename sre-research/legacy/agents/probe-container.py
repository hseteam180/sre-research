"""Check the actual isolated candidate runtime and provider route with a tiny call."""
from pathlib import Path
from dotenv import dotenv_values

from clients.yandex_sre.launch import load_settings
from sregym.service.container_runner import ContainerConfig, ContainerRunner, ExecInput
from sregym.service.internet_policy import EndpointRule, InternetPolicy
from sregym.service.provider_endpoints import provider_endpoint_rules

settings = load_settings(Path.home()/'.env','deepseek-v4.1-flash/latest','deepseek-v4.1-flash/latest')
policy = InternetPolicy.from_mode('filtered',agent_name='yandex_sre',model_id=settings['model'],
                                  additional_allowed_endpoints=[settings['base']])
environment = {'AGENT_API_BASE':settings['base'],'AGENT_API_KEY':settings['key'],'AGENT_MODEL_ID':settings['model']}
assert provider_endpoint_rules(policy,environment)==(EndpointRule.host_from_url(settings['base']),)
try:
    provider_endpoint_rules(policy,{})
except ValueError:
    pass
else:
    raise SystemExit('Missing explicit endpoint was unexpectedly accepted')
print('Restricted provider route checks: OK')
config = ContainerConfig(image='sregym-yandex-sre:0.4', internet_policy=policy,
                         cluster_access=False, forward_host_credentials=False,
                         env_vars=environment, logs_path=Path('/opt/sregym/.deployment/provider-probe-logs'))
runner = ContainerRunner(config)
try:
    result=runner.run_sync(ExecInput(command="python -c 'from clients.yandex_sre.driver import run_preflight; run_preflight()'",
                                    label='yandex-provider-probe',timeout=180))
    if result.returncode:
        output=result.stdout+'\n'+result.stderr
        output=output.replace(settings['key'],'<api-key-masked>').replace(settings['project'],'<project>')
        print(output[-3000:])
        raise SystemExit('Isolated provider probe failed')
    print('Isolated candidate and Yandex Cloud connection: OK')
finally:
    runner.close()
