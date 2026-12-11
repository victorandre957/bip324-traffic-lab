import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock
import yaml
from scripts.run_simulation import NETEM, SimulationPaths, SimulationRunner

LAB=Path(__file__).resolve().parents[1]


class SharedNetworkTests(unittest.TestCase):
 def test_seeded_role_independent_ranges(self):
  for name in ['tank-0001','noise-generator-noise-https-client-0','noise-generator-noise-torrent-server']:
   a=NETEM.conditions('seed-a',name)
   self.assertEqual(a,NETEM.conditions('seed-a',name))
   self.assertNotEqual(a,NETEM.conditions('seed-b',name))
   self.assertTrue(5<=a['delay_ms']<=150)
   self.assertTrue(1<=a['jitter_ms']<=38)
 def test_preserves_existing_wait_init(self):
  docs=[{'kind':'Pod','metadata':{'name':'noise-a','labels':{'app':'noise-generator'}},'spec':{'initContainers':[{'name':'wait'}],'containers':[{'name':'app'}]}},{'kind':'Service'}]
  result=NETEM.shape_noise_documents(docs,'seed')
  self.assertEqual([c['name'] for c in result[0]['spec']['initContainers']],['latency-shaper','wait'])
  self.assertIn('set -eu',result[0]['spec']['initContainers'][0]['args'][0])
 def test_runner_changes_only_copy_and_preserves_pruning(self):
  original=(LAB/'network.yaml').read_bytes()
  with tempfile.TemporaryDirectory() as d:
   root=Path(d)
   runner=SimulationRunner(30,'test',SimulationPaths(LAB.parent,LAB,root,Path('warnet')),seed='x',network_profile='shared-delay-v1',node_start_profile='mixed',steady_state_coverage=True)
   runner._run_directory=root;runner.commands=Mock();runner._deploy_network()
   network=yaml.safe_load((root/'deployment/network.yaml').read_text())
   for node in network['nodes']:
    shapers=[c for c in node['extraContainers'] if c['name']=='latency-shaper']
    self.assertEqual(len(shapers),1)
    setting=NETEM.conditions('x',node['name'])
    self.assertIn(f"delay {setting['delay_ms']}ms {setting['jitter_ms']}ms",shapers[0]['args'][0])
   self.assertIn('fastprune=1',network['nodes'][1]['config'])
   self.assertEqual(runner.commands.run.call_args.kwargs['env']['BIP324_TRAFFIC_LAB_NETWORK_PROFILE'],'shared-delay-v1')
  self.assertEqual((LAB/'network.yaml').read_bytes(),original)
 def test_helm_renders_all_background_pods(self):
  sys.modules.setdefault('warnet',types.ModuleType('warnet'))
  process=types.ModuleType('warnet.process');process.run_command=lambda c:None
  sys.modules.setdefault('warnet.process',process)
  spec=importlib.util.spec_from_file_location('network_noise_plugin',LAB/'deploy/hooks/noise-generator/plugin.py')
  module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
  release=module.HelmRelease('noise-generator',LAB/'deploy/noise','isolated-test','noise-generator')
  with tempfile.TemporaryDirectory() as d:
   shaped=release.shaped_chart('seed','background-heavy',d)
   text=subprocess.run(['helm','template','noise-generator',str(shaped.chart_path),'--namespace','isolated-test'],check=True,capture_output=True,text=True).stdout
   docs=list(yaml.safe_load_all(text));pods=[x for x in docs if x and x['kind']=='Pod']
   self.assertGreater(len(pods),20)
   for pod in pods:
    self.assertEqual(pod['spec']['initContainers'][0]['name'],'latency-shaper')
    setting=NETEM.conditions('seed',pod['metadata']['name'])
    self.assertIn(f"delay {setting['delay_ms']}ms {setting['jitter_ms']}ms",pod['spec']['initContainers'][0]['args'][0])
   self.assertTrue(any(x['kind']=='ConfigMap' and x.get('data') for x in docs if x))
   scripts=next(x['data'] for x in docs if x and x['kind']=='ConfigMap' and x.get('data'))
   for path in (LAB/'deploy/noise/scripts').iterdir():
    if path.is_file():self.assertEqual(scripts[path.name],path.read_text())
 def test_refuses_unconfirmed_shaping(self):
  with tempfile.TemporaryDirectory() as d:
   runner=SimulationRunner(30,'test',SimulationPaths(LAB.parent,LAB,Path(d),Path('warnet')),seed='x',network_profile='shared-delay-v1')
   names=['tank-0001','tank-0002','tank-0003','tank-0004','tank-0005']
   pods=[{'metadata':{'name':n}} for n in names]+[{'metadata':{'name':'noise-test','labels':{'app':'noise-generator'}}}]
   runner._pods=Mock(return_value={'items':pods});runner.commands=Mock();runner.commands.output.return_value='[netem] failed'
   with self.assertRaisesRegex(Exception,'not confirmed'):runner._validate_shared_network_conditions()


if __name__=='__main__':unittest.main()
